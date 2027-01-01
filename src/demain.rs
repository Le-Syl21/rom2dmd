//! Data East / Sega main board of the games with a dot matrix display, run together with its
//! display board: the whole machine.
//!
//! The display boards emulated alone (`de16`, `de32`, `de64`) play the scenes stored in the
//! display ROM. The pages a game composes itself (ROM versions, credits, high scores, replay
//! value, ...) are scene commands that carry text and numbers only the game program knows:
//! to see them the game has to run. This module runs it.
//!
//! From PinMAME `s11.c` (Data East kept the Williams System 11 design):
//! - a 6808 at 1 MHz; IRQ every 928 cycles, held for 32
//! - 0x0000-0x1fff battery-backed RAM (0xff when new)
//! - six 6821 PIAs at 0x2100, 0x2400, 0x2800, 0x2c00, 0x3000, 0x3400; 0x2200 solenoid latch
//! - 0x4000-0xffff ROM
//! - PIA 0x2c00: port A = the byte for the display board; port B bit 0 = strobe (rising
//!   edge), bit 1 = display board reset (falling edge), bit 7 = BUSY (128x32: bits 3-6 =
//!   the board's status)
//! - PIA 0x3400 port A: the display board's status (192x64), BUSY and status (128x16)
//! - PIA 0x3000: port B selects a switch column, port A reads its rows
//! - PIA 0x2800: CA1 / CB1 = the two service buttons, presented while IRQ is held
//!
//! Lamps, solenoids and sound are not emulated: the sound boards of these games do not
//! answer the main board.

use crate::scan::Dmd;
use mc6801_core::{Cpu, CpuVariant, Memory};

/// Main CPU clock.
pub const CLOCK_HZ: u64 = 1_000_000;
/// CPU cycles between two IRQs, and how long the line is held.
const IRQ_PERIOD: u64 = 928;
const IRQ_HELD: u64 = 32;

/// Which display board the main board talks to (they are wired differently).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Display {
    De16,
    De32,
    De64,
}

/// A 6821 PIA, as far as these boards use it (PinMAME `6821pia.c`): two ports with their
/// direction registers, CA1 / CB1 inputs with their interrupt flags.
#[derive(Clone, Default)]
pub struct Pia {
    ddr: [u8; 2],
    out: [u8; 2],
    ctl: [u8; 2],
    c1: [bool; 2],
    c1_seen: [bool; 2],
    irq1: [bool; 2],
    irq: [bool; 2],
}

impl Pia {
    /// The pins of a port, as the outside sees them (`None` while all are inputs).
    fn pins(&self, side: usize) -> Option<u8> {
        (self.ddr[side] != 0).then_some(self.out[side] & self.ddr[side])
    }

    /// Recompute the interrupt output of a side; true when it changed.
    fn update_irq(&mut self, side: usize) -> bool {
        let new = self.irq1[side] && self.ctl[side] & 0x01 != 0;
        let changed = new != self.irq[side];
        self.irq[side] = new;
        changed
    }

    /// Register read. `input` is what the port's input pins carry. Returns the value and
    /// whether an interrupt output changed.
    fn read(&mut self, offset: u16, input: u8) -> (u8, bool) {
        let side = (offset as usize >> 1) & 1;
        if offset & 1 == 1 {
            return (
                self.ctl[side] | if self.irq1[side] { 0x80 } else { 0 },
                false,
            );
        }
        if self.ctl[side] & 0x04 == 0 {
            return (self.ddr[side], false);
        }
        let v = (self.out[side] & self.ddr[side]) | (input & !self.ddr[side]);
        self.irq1[side] = false;
        (v, self.update_irq(side))
    }

    /// Register write. Returns whether the port's pins were driven again and whether an
    /// interrupt output changed.
    fn write(&mut self, offset: u16, v: u8) -> (bool, bool) {
        let side = (offset as usize >> 1) & 1;
        if offset & 1 == 1 {
            self.ctl[side] = v & 0x3f;
            return (false, self.update_irq(side));
        }
        if self.ctl[side] & 0x04 != 0 {
            self.out[side] = v;
            (self.ddr[side] != 0, false)
        } else if self.ddr[side] != v {
            self.ddr[side] = v;
            (v != 0, false)
        } else {
            (false, false)
        }
    }

    /// Drive CA1 (side 0) or CB1 (side 1); true when an interrupt output changed. The
    /// first level given only sets the line.
    fn set_c1(&mut self, side: usize, level: bool) -> bool {
        let mut changed = false;
        if self.c1_seen[side] && self.c1[side] != level {
            let rising = self.ctl[side] & 0x02 != 0;
            if level == rising {
                self.irq1[side] = true;
                changed = self.update_irq(side);
            }
        }
        self.c1_seen[side] = true;
        self.c1[side] = level;
        changed
    }
}

/// What the main board asks of the display board.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ToDisplay {
    Byte(u8),
    Reset,
}

/// Everything the main CPU sees.
pub struct Bus {
    /// Battery-backed RAM, 8 KiB.
    pub ram: Vec<u8>,
    /// The 64 KiB the ROMs are placed in; the CPU sees 0x4000-0xffff of it.
    region: Vec<u8>,
    pub pia: [Pia; 6],
    /// Switch matrix: `sw[column]` = the rows closed in columns 1..=8.
    pub sw: [u8; 9],
    /// The country jumper (PIA 0x2800 port A bit 7).
    pub jumper: bool,
    /// The two service buttons (black, green).
    pub advance: bool,
    pub updown: bool,
    display: Display,
    /// The display board's lines, refreshed before each instruction.
    busy: bool,
    status: u8,
    data: u8,
    ctrl: u8,
    sw_col: u8,
    to_display: Vec<ToDisplay>,
    pia_irq: bool,
    irq_line: bool,
}

impl Bus {
    /// A byte as the CPU would read it, without the side effects of a read (PIAs read 0).
    pub fn peek_at(&self, addr: u16) -> u8 {
        self.peek(addr)
    }

    /// The switch column being read (1..=8).
    pub fn switch_column(&self) -> usize {
        column(self.sw_col)
    }

    /// PinMAME `s11_irqline`: the IRQ line, and the service buttons it gates.
    fn irqline(&mut self, state: bool) {
        if state {
            self.irq_line = true;
            let (a, b) = (!self.advance, self.updown);
            self.button_line(0, a);
            self.button_line(1, b);
        } else if !self.pia_irq {
            self.irq_line = false;
            self.button_line(0, true);
            self.button_line(1, true);
        }
    }

    fn button_line(&mut self, side: usize, level: bool) {
        if self.pia[2].set_c1(side, level) {
            self.shared_irq();
        }
    }

    /// The PIAs share the IRQ line.
    fn shared_irq(&mut self) {
        self.pia_irq = self.pia.iter().any(|p| p.irq[0] || p.irq[1]);
        self.irqline(self.pia_irq);
    }

    fn pia_read(&mut self, n: usize, offset: u16) -> u8 {
        let side_b = offset & 2 != 0;
        let input = match (n, side_b, self.display) {
            (2, false, _) => (self.jumper as u8) << 7,
            (3, true, Display::De32) => ((self.busy as u8) << 7) | (self.status << 3),
            (3, true, Display::De64) => (self.busy as u8) << 7,
            (4, false, _) => self.sw[column(self.sw_col)],
            (5, false, Display::De64) => self.status,
            (5, false, Display::De16) => self.busy as u8 | (self.status << 1),
            _ => 0,
        };
        let (v, irq) = self.pia[n].read(offset, input);
        if irq {
            self.shared_irq();
        }
        v
    }

    fn pia_write(&mut self, n: usize, offset: u16, v: u8) {
        let (driven, irq) = self.pia[n].write(offset, v);
        if driven {
            let side = (offset as usize >> 1) & 1;
            let pins = self.pia[n].pins(side).unwrap_or(0);
            match (n, side) {
                (3, 0) => self.data = pins,
                (3, 1) => {
                    if !self.ctrl & pins & 0x01 != 0 {
                        self.to_display.push(ToDisplay::Byte(self.data));
                        self.busy = true;
                    }
                    if self.ctrl & !pins & 0x02 != 0 {
                        self.to_display.push(ToDisplay::Reset);
                    }
                    self.ctrl = pins;
                }
                // the lowest column selected is the one read
                (4, 1) => self.sw_col = 1u8.checked_shl(pins.trailing_zeros()).unwrap_or(0),
                _ => {}
            }
        }
        if irq {
            self.shared_irq();
        }
    }
}

/// Switch matrix column (1..=8) of a column-select bit; no bit reads column 1, as PinMAME.
fn column(sel: u8) -> usize {
    if sel == 0 {
        1
    } else {
        sel.trailing_zeros() as usize + 1
    }
}

fn pia_of(addr: u16) -> Option<usize> {
    match addr {
        0x2100..=0x2103 => Some(0),
        0x2400..=0x2403 => Some(1),
        0x2800..=0x2803 => Some(2),
        0x2c00..=0x2c03 => Some(3),
        0x3000..=0x3003 => Some(4),
        0x3400..=0x3403 => Some(5),
        _ => None,
    }
}

impl Memory for Bus {
    fn read(&mut self, addr: u16) -> u8 {
        match addr {
            0x0000..=0x1fff => self.ram[addr as usize],
            _ => match pia_of(addr) {
                Some(n) => self.pia_read(n, addr & 3),
                // nothing decodes the holes below 0x4000: PinMAME returns what the ROM
                // image holds there, and the ROM code never counts on it
                None => self.region[addr as usize],
            },
        }
    }

    fn peek(&self, addr: u16) -> u8 {
        match addr {
            0x0000..=0x1fff => self.ram[addr as usize],
            _ if pia_of(addr).is_some() => 0,
            _ => self.region[addr as usize],
        }
    }

    fn write(&mut self, addr: u16, value: u8) {
        match addr {
            0x0000..=0x1fff => self.ram[addr as usize] = value,
            _ => {
                if let Some(n) = pia_of(addr) {
                    self.pia_write(n, addr & 3, value);
                }
            }
        }
    }
}

/// Place main board ROM files in the 64 KiB the CPU addresses. `layout` is the name of
/// PinMAME's ROM macro: `x0` one 64 KiB file, `x8` one 32 KiB file at 0x8000, `48` 16 KiB
/// at 0x4000 + 32 KiB at 0x8000, `88` two 32 KiB files.
pub fn region(layout: &str, files: &[&[u8]]) -> Result<Vec<u8>, String> {
    let plan: &[(usize, usize)] = match layout {
        "x0" => &[(0x0000, 0x10000)],
        "x8" => &[(0x8000, 0x8000)],
        "48" => &[(0x4000, 0x4000), (0x8000, 0x8000)],
        "88" => &[(0x0000, 0x8000), (0x8000, 0x8000)],
        other => return Err(format!("unknown main board ROM layout {other}")),
    };
    if plan.len() != files.len() {
        return Err(format!(
            "layout {layout} takes {} ROM file(s), {} given",
            plan.len(),
            files.len()
        ));
    }
    let mut region = vec![0u8; 0x10000];
    for (&(at, len), f) in plan.iter().zip(files) {
        if f.len() != len {
            return Err(format!(
                "main board ROM of {} bytes where layout {layout} takes {len}",
                f.len()
            ));
        }
        region[at..at + len].copy_from_slice(f);
    }
    Ok(region)
}

/// The main board and its display board.
pub struct Machine<B: Dmd> {
    pub cpu: Cpu,
    pub bus: Bus,
    pub dmd: B,
    cycles: u64,
    next_irq: u64,
    irq_off: Option<u64>,
    /// Instructions until the one whose interrupt check uses the line's earlier state.
    late_check: u8,
    /// Display board time owed, in (main cycles x display clock).
    owed: u64,
    dmd_target: u64,
    /// Every byte and reset sent to the display board: (main CPU cycle, what).
    pub sent: Vec<(u64, ToDisplay)>,
}

impl<B: Dmd> Machine<B> {
    /// A machine at power-on with new (never written) battery-backed RAM.
    pub fn new(region: Vec<u8>, display: Display, dmd: B) -> Self {
        let mut bus = Bus {
            ram: vec![0xff; 0x2000],
            region,
            pia: Default::default(),
            sw: [0; 9],
            jumper: false,
            advance: false,
            updown: false,
            display,
            busy: false,
            status: 0,
            data: 0,
            ctrl: 0,
            sw_col: 0,
            to_display: Vec::new(),
            pia_irq: false,
            irq_line: false,
        };
        let mut cpu = Cpu::with_variant(CpuVariant::MC6808);
        cpu.reset(&mut bus);
        let dmd_target = dmd.cycles();
        Machine {
            cpu,
            bus,
            dmd,
            cycles: 0,
            next_irq: IRQ_PERIOD,
            irq_off: None,
            late_check: 0,
            owed: 0,
            dmd_target,
            sent: Vec::new(),
        }
    }

    /// Main CPU cycles since power-on.
    pub fn cycles(&self) -> u64 {
        self.cycles
    }

    /// One main CPU instruction (or interrupt entry), the display board following.
    /// Returns the main CPU cycles it took.
    pub fn step(&mut self) -> u64 {
        let line_before = self.bus.irq_line;
        if self.cycles >= self.next_irq {
            self.irq_off = Some(self.next_irq + IRQ_HELD);
            self.next_irq += IRQ_PERIOD;
            self.bus.irqline(true);
        }
        if self.irq_off.is_some_and(|t| self.cycles >= t) {
            self.irq_off = None;
            self.bus.irqline(false);
        }
        self.bus.busy = self.dmd.busy();
        self.bus.status = self.dmd.status();
        // RTI, CLI and TAP look at the IRQ line as they end, before the timers that expired
        // during them are served (PinMAME's order, kept to stay comparable with it)
        let mut line = self.bus.irq_line;
        if self.late_check > 0 {
            self.late_check -= 1;
            line |= self.late_check == 0 && line_before;
        }
        self.cpu.set_irq(line);
        let before = *self.cpu.registers();
        let op = self.bus.peek(before.pc);
        let c = self.cpu.step(&mut self.bus).max(1);
        self.cycles += c;
        let after = self.cpu.registers();
        let entered = after.s == before.s.wrapping_sub(7) && op != 0x3f;
        if !entered {
            match op {
                0x3b => self.late_check = 1,
                0x06 | 0x0e => self.late_check = 2,
                _ => {}
            }
        }
        for e in std::mem::take(&mut self.bus.to_display) {
            self.sent.push((self.cycles, e));
            match e {
                ToDisplay::Byte(b) => self.dmd.send(b),
                ToDisplay::Reset => self.dmd.reset(),
            }
        }
        // the display board catches up with the main CPU (its own overshoot is not owed)
        self.owed += c * B::CLOCK_HZ;
        self.dmd_target += self.owed / CLOCK_HZ;
        self.owed %= CLOCK_HZ;
        let now = self.dmd.cycles();
        if self.dmd_target > now {
            self.dmd.run(self.dmd_target - now);
        }
        c
    }

    /// Run for `cycles` main CPU cycles.
    pub fn run(&mut self, cycles: u64) {
        let end = self.cycles + cycles;
        while self.cycles < end {
            self.step();
        }
    }
}

/// Pictures with their time: (ms since power-on, one level per dot).
pub type Frames = Vec<(u64, Vec<u8>)>;

/// Start recording what the machine shows, consecutive duplicates removed.
fn record_frames<B: Dmd>(m: &mut Machine<B>) -> std::rc::Rc<std::cell::RefCell<Frames>> {
    let frames = std::rc::Rc::new(std::cell::RefCell::new(Frames::new()));
    let sink = frames.clone();
    m.dmd.set_on_frame(Box::new(move |t, f| {
        let mut v = sink.borrow_mut();
        if v.last().is_none_or(|l| l.1.as_slice() != f) {
            v.push((t * 1000 / B::CLOCK_HZ, f.to_vec()));
        }
    }));
    frames
}

/// What a machine showed and was told while it ran.
pub struct Recording {
    /// Pictures, consecutive duplicates removed.
    pub frames: Frames,
    /// What the main board sent to the display board: (ms since power-on, what).
    pub sent: Vec<(u64, ToDisplay)>,
}

/// Run a machine for `seconds` from where it is and record it.
pub fn record<B: Dmd>(m: &mut Machine<B>, seconds: f64) -> Recording {
    let frames = record_frames(m);
    let first = m.sent.len();
    m.run((seconds * CLOCK_HZ as f64) as u64);
    m.dmd.set_on_frame(Box::new(|_, _| {}));
    let sent = m.sent[first..]
        .iter()
        .map(|&(t, e)| (t * 1000 / CLOCK_HZ, e))
        .collect();
    Recording {
        frames: std::mem::take(&mut *frames.borrow_mut()),
        sent,
    }
}

/// A packet the main board sent to the display board.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Packet {
    /// Milliseconds since power-on, first byte.
    pub at_ms: u64,
    /// Milliseconds since power-on, last byte.
    pub end_ms: u64,
    /// How many times the main board had reset the display board before.
    pub resets: u32,
    /// Where it is in what the main board sent: its length byte and its last byte.
    pub span: (usize, usize),
    /// The bytes after the length byte: the command, then its arguments.
    pub bytes: Vec<u8>,
}

impl Packet {
    /// The packet as scan tokens: the length byte, then the bytes, in hexadecimal.
    pub fn tokens(&self) -> String {
        let mut t = format!("{:x}", self.bytes.len());
        for b in &self.bytes {
            t.push_str(&format!(",{b:x}"));
        }
        t
    }

    /// The bytes in hexadecimal, separated by spaces.
    pub fn hex(&self) -> String {
        let h: Vec<String> = self.bytes.iter().map(|b| format!("{b:02x}")).collect();
        h.join(" ")
    }

    /// The text the arguments carry: runs of 3 or more printable characters with a letter,
    /// joined by one space.
    pub fn text(&self) -> Option<String> {
        // a scene command (0x1b, 0x9b) is followed by the scene's number
        let skip = if self.bytes.first().is_some_and(|b| b & 0x7f == 0x1b) {
            2
        } else {
            1
        };
        let args = self.bytes.get(skip..)?;
        let chars: String = args
            .iter()
            .map(|&b| {
                if (0x20..0x7f).contains(&b) {
                    b as char
                } else {
                    '\n'
                }
            })
            .collect();
        let words: Vec<String> = chars
            .split('\n')
            .map(|w| w.split_whitespace().collect::<Vec<_>>().join(" "))
            .filter(|w| w.len() >= 3 && w.chars().any(|c| c.is_ascii_alphabetic()))
            .collect();
        (!words.is_empty()).then(|| words.join(" "))
    }
}

/// The longest silence inside a packet, in ms (its bytes come about 2 ms apart): after it the
/// board takes the next byte for a new packet.
const PACKET_GAP_MS: u64 = 50;
/// Packets less than this apart (ms) are sent together: what prepares a scene, then the scene.
const BURST_GAP_MS: u64 = 300;

/// Split what the main board sent into packets: a length byte, then that many bytes. Empty
/// packets are dropped, and so is the packet a display reset or a long silence cuts.
pub fn packets(sent: &[(u64, ToDisplay)]) -> Vec<Packet> {
    let mut out = Vec::new();
    let mut cur: Option<(Packet, usize)> = None;
    let mut resets = 0;
    for (k, &(t, e)) in sent.iter().enumerate() {
        let ms = t * 1000 / CLOCK_HZ;
        match e {
            ToDisplay::Reset => {
                resets += 1;
                cur = None;
            }
            ToDisplay::Byte(b) => {
                match cur.take().filter(|(p, _)| ms - p.end_ms <= PACKET_GAP_MS) {
                    None if b == 0 => {}
                    None => {
                        let p = Packet {
                            at_ms: ms,
                            end_ms: ms,
                            resets,
                            span: (k, k),
                            bytes: Vec::with_capacity(b as usize),
                        };
                        cur = Some((p, b as usize));
                    }
                    Some((mut p, n)) => {
                        p.bytes.push(b);
                        p.end_ms = ms;
                        p.span.1 = k;
                        if p.bytes.len() == n {
                            out.push(p);
                        } else {
                            cur = Some((p, n));
                        }
                    }
                }
            }
        }
    }
    out
}

/// Packets sent together (less than `BURST_GAP_MS` apart, no display reset between them).
pub fn bursts(packets: &[Packet]) -> Vec<&[Packet]> {
    let mut out = Vec::new();
    let mut from = 0;
    for k in 1..=packets.len() {
        let cut = k == packets.len()
            || packets[k].resets != packets[k - 1].resets
            || packets[k].at_ms - packets[k - 1].end_ms >= BURST_GAP_MS;
        if cut {
            out.push(&packets[from..k]);
            from = k;
        }
    }
    out
}

/// A page the main board composes: packets sent together, at least one of them with
/// arguments (text, numbers) or not a scene command.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Page {
    /// Milliseconds since power-on of its first appearance.
    pub at_ms: u64,
    /// Its packets, without those of the screen preparation.
    pub packets: Vec<Packet>,
}

impl Page {
    /// The page as scan tokens: each packet, then the wait before the next one.
    pub fn tokens(&self) -> String {
        let mut t = String::new();
        for (k, p) in self.packets.iter().enumerate() {
            if k > 0 {
                let gap = p.at_ms.saturating_sub(self.packets[k - 1].end_ms).max(10);
                t.push_str(&format!(",w{gap},"));
            }
            t.push_str(&p.tokens());
        }
        t
    }

    /// The packets in hexadecimal, separated by ` / `.
    pub fn hex(&self) -> String {
        let h: Vec<String> = self.packets.iter().map(Packet::hex).collect();
        h.join(" / ")
    }

    /// The text of its packets.
    pub fn text(&self) -> Option<String> {
        let t: Vec<String> = self.packets.iter().filter_map(Packet::text).collect();
        (!t.is_empty()).then(|| t.join(" "))
    }
}

/// What a game's attract mode tells about its display: found by running the whole machine
/// from power-on with factory-new memory and every switch open.
#[derive(Clone, Debug, Default)]
pub struct Attract {
    /// What the game sends just before its first scene, apart from scenes: how it prepares
    /// the display (clears the screen) before it plays one.
    pub prelude: Vec<Packet>,
    /// The pages only the main board can compose, each once, at its first appearance.
    pub pages: Vec<Page>,
    /// The scenes sent without arguments, each id once, at its first appearance.
    pub ids: Vec<Packet>,
    /// Machine seconds run.
    pub seconds: f64,
    /// Why the run ended.
    pub end: End,
    /// The attract cycle: (start, length) in ms since power-on, when the sequence of scenes
    /// was seen repeating.
    pub cycle_ms: Option<(u64, u64)>,
    /// What the display showed from power-on to the end of the first attract cycle (to the
    /// end of the run when none was seen), consecutive duplicates removed.
    pub frames: Frames,
}

/// Why an attract run ended.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum End {
    /// The attract cycle was seen and nothing new came any more: every page is known.
    Settled,
    /// The main board stopped sending (or never sent a scene): a machine that does not run
    /// its attract mode here.
    Silent,
    /// The time limit: no cycle was seen, or new pages were still coming.
    #[default]
    Limit,
}

/// A scene sent without arguments: the scene command, then the scene's number.
fn plain_scene(p: &Packet, scene_cmd: u8) -> bool {
    p.bytes.len() == 2 && p.bytes[0] == scene_cmd
}

/// The screen preparation: the packets of the first burst holding a plain scene, up to that
/// scene, apart from scenes.
fn prelude_of(all: &[Packet], scene_cmd: u8) -> Option<Vec<Packet>> {
    let burst = bursts(all)
        .into_iter()
        .find(|b| b.iter().any(|p| plain_scene(p, scene_cmd)))?;
    let n = burst.iter().position(|p| plain_scene(p, scene_cmd))?;
    let mut out: Vec<Packet> = Vec::new();
    for p in burst[..n]
        .iter()
        .filter(|p| p.bytes.first() != Some(&scene_cmd))
    {
        if !out.iter().any(|q| q.bytes == p.bytes) {
            out.push(p.clone());
        }
    }
    Some(out)
}

/// What the main board did to the display board from power-on to its first scene without
/// arguments, as scan tokens (waits, bytes, `r` for a reset) counted from power-on: played on
/// a fresh board, they put it in the state in which the game starts its first scene. The
/// pages sent on the way (packets with arguments outside the burst of that scene) are left
/// out, their time kept: a scene played alone would show their bytes where it expects its
/// own arguments. `byte_ms` is what the scan spends on each byte it sends. None when no such
/// scene was sent.
pub fn prelude_tokens(sent: &[(u64, ToDisplay)], scene_cmd: u8, byte_ms: f64) -> Option<String> {
    let all = packets(sent);
    let burst = bursts(&all)
        .into_iter()
        .find(|b| b.iter().any(|p| plain_scene(p, scene_cmd)))?;
    let first = burst.iter().find(|p| plain_scene(p, scene_cmd))?;
    let page = |k: usize| {
        all.iter().any(|p| {
            p.span.1 < burst[0].span.0 && p.bytes.len() > 1 && (p.span.0..=p.span.1).contains(&k)
        })
    };
    let mut tokens: Vec<String> = Vec::new();
    // where the scan is, in ms since power-on
    let mut now = 0.0;
    for (k, &(t, e)) in sent.iter().enumerate().take(first.span.0) {
        if page(k) {
            continue;
        }
        let wait = (t as f64 * 1000.0 / CLOCK_HZ as f64 - now).floor();
        if wait >= 1.0 {
            tokens.push(format!("w{wait}"));
            now += wait;
        }
        match e {
            ToDisplay::Reset => tokens.push("r".into()),
            ToDisplay::Byte(b) => {
                tokens.push(format!("{b:x}"));
                now += byte_ms;
            }
        }
    }
    Some(tokens.join(","))
}

/// Run a machine from power-on until its first scene without arguments (at most `max_s`
/// seconds) and return `prelude_tokens` of what it sent. None when no such scene came.
pub fn prelude<B: Dmd>(
    m: &mut Machine<B>,
    scene_cmd: u8,
    max_s: f64,
    byte_ms: f64,
) -> Option<String> {
    while m.cycles() < (max_s * CLOCK_HZ as f64) as u64 {
        m.run(CLOCK_HZ);
        if packets(&m.sent).iter().any(|p| plain_scene(p, scene_cmd)) {
            return prelude_tokens(&m.sent, scene_cmd, byte_ms);
        }
    }
    None
}

/// The shortest scene sequence taken for an attract cycle, in scenes and in ms.
const MIN_CYCLE: usize = 6;
const MIN_CYCLE_MS: u64 = 30_000;
/// Seconds without any plain scene after which a machine is taken for not running its attract
/// mode (a main board this emulation does not drive well enough), and seconds of silence
/// after which it is taken for stalled.
const NO_SCENE_S: f64 = 120.0;
const SILENT_MS: u64 = 120_000;

/// The attract cycle in `scenes` (the packets starting with the scene command, in order): the
/// shortest stretch of at least `MIN_CYCLE` scenes and `MIN_CYCLE_MS` that the machine has
/// just played twice in a row. Scenes count by their number only and a run of packets with
/// the same number counts once: many games show another variant of a page at each round (the
/// next line of a message, the next name of the credits). The scene being played at the end
/// is left out, its run of packets may not be over. A stretch that only starts repeating
/// later after power-on than it is long is not taken: it is a part played twice inside a
/// longer round (two halves of an attract mode that differ by one scene at the end).
/// Returns the start of the first round played (ms since power-on), the length of a round,
/// and whether the first two rounds were the same byte for byte.
fn cycle(scenes: &[&Packet]) -> Option<(u64, u64, bool)> {
    // (scene number, its first packet)
    let mut runs: Vec<(Option<u8>, usize)> = Vec::new();
    for (k, p) in scenes.iter().enumerate() {
        let id = p.bytes.get(1).copied();
        if runs.last().is_none_or(|r| r.0 != id) {
            runs.push((id, k));
        }
    }
    let at = |r: usize| scenes[runs[r].1].at_ms;
    let len = runs.len().checked_sub(1)?;
    let same = |x: usize, y: usize, n: usize| (0..n).all(|k| runs[x + k].0 == runs[y + k].0);
    (MIN_CYCLE..=len / 2).find_map(|n| {
        if !same(len - 2 * n, len - n, n) || at(len - n) - at(len - 2 * n) < MIN_CYCLE_MS {
            return None;
        }
        // back to where the rounds began
        let mut first = len - 2 * n;
        while first > 0 && runs[first - 1].0 == runs[first - 1 + n].0 {
            first -= 1;
        }
        let (from, round) = (at(first), at(first + n) - at(first));
        let bytes = |r: usize| scenes[runs[r].1..runs[r + n].1].iter().map(|p| &p.bytes);
        (from <= round).then(|| (from, round, bytes(first).eq(bytes(first + n))))
    })
}

/// Run a machine from power-on through its attract mode. `scene_cmd` is the display board's
/// scene command (0x9b, or 0x1b on the 128x16 board). The run looks for the attract cycle
/// for `cycle_s` seconds at most. Once it is seen, the run goes on while the main board
/// still sends something new (a page may change at each round), until two rounds have
/// brought nothing or `max_s` seconds have passed.
pub fn attract<B: Dmd>(m: &mut Machine<B>, scene_cmd: u8, cycle_s: f64, max_s: f64) -> Attract {
    const SLICE_S: u64 = 20;
    let mut a = Attract::default();
    let frames = record_frames(m);
    let mut all = Vec::new();
    let limit = |a: &Attract| if a.cycle_ms.is_some() { max_s } else { cycle_s };
    while m.cycles() < (limit(&a) * CLOCK_HZ as f64) as u64 {
        m.run(SLICE_S * CLOCK_HZ);
        all = packets(&m.sent);
        let now_ms = m.cycles() * 1000 / CLOCK_HZ;
        let no_scene = !all.iter().any(|p| plain_scene(p, scene_cmd));
        let last = all.last().map_or(0, |p| p.end_ms);
        if now_ms as f64 >= NO_SCENE_S * 1000.0 && no_scene || now_ms >= last + SILENT_MS {
            a.end = End::Silent;
            break;
        }
        if a.cycle_ms.is_none() {
            let scenes: Vec<&Packet> = all
                .iter()
                .filter(|p| p.bytes.first() == Some(&scene_cmd))
                .collect();
            let Some((from, len, exact)) = cycle(&scenes) else {
                continue;
            };
            a.cycle_ms = Some((from, len));
            // the pictures are kept to the end of the first round only
            m.dmd.set_on_frame(Box::new(|_, _| {}));
            if exact {
                a.end = End::Settled;
                break;
            }
        }
        if let Some((_, len)) = a.cycle_ms {
            // when the main board last sent something it had not sent before
            let mut seen = std::collections::HashSet::new();
            let new = all.iter().filter(|p| seen.insert(&p.bytes)).last();
            if now_ms >= new.map_or(0, |p| p.at_ms) + 2 * len + SLICE_S * 1000 {
                a.end = End::Settled;
                break;
            }
        }
    }
    m.dmd.set_on_frame(Box::new(|_, _| {}));
    a.frames = std::mem::take(&mut *frames.borrow_mut());
    if let Some((from, len)) = a.cycle_ms {
        a.frames.retain(|f| f.0 < from + len);
    }
    a.seconds = m.cycles() as f64 / CLOCK_HZ as f64;
    a.prelude = prelude_of(&all, scene_cmd).unwrap_or_default();
    for burst in bursts(&all) {
        // without the screen preparation, which the scan sends before every scene anyway
        let own: Vec<Packet> = burst
            .iter()
            .filter(|p| !a.prelude.iter().any(|q| q.bytes == p.bytes))
            .cloned()
            .collect();
        if own.iter().all(|p| plain_scene(p, scene_cmd)) {
            for p in own {
                if !a.ids.iter().any(|q| q.bytes == p.bytes) {
                    a.ids.push(p);
                }
            }
        } else if !a.pages.iter().any(|q| {
            q.packets.len() == own.len()
                && q.packets.iter().zip(&own).all(|(x, y)| x.bytes == y.bytes)
        }) {
            a.pages.push(Page {
                at_ms: own[0].at_ms,
                packets: own,
            });
        }
    }
    a
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn pia_ports_and_c1() {
        let mut p = Pia::default();
        // direction register first (control bit 2 clear), then the port
        assert_eq!(p.write(0, 0x0f), (true, false));
        assert_eq!(p.write(1, 0x04), (false, false));
        assert_eq!(p.write(0, 0xa5), (true, false));
        assert_eq!(p.pins(0), Some(0x05));
        assert_eq!(p.read(0, 0xf0).0, 0xf5);
        // CB1 rising edge with its interrupt enabled
        p.write(3, 0x07);
        assert!(!p.set_c1(1, false), "the first level only sets the line");
        assert!(p.set_c1(1, true));
        assert_eq!(p.read(3, 0).0 & 0x80, 0x80);
        // reading the port clears the flag and the interrupt
        assert!(p.read(2, 0).1);
        assert_eq!(p.read(3, 0).0 & 0x80, 0);
    }

    #[test]
    fn packet_framing() {
        use ToDisplay::{Byte, Reset};
        // (ms, what): a packet cut by a reset, an empty one, a lone byte followed by a long
        // silence, a burst of three packets, a page half a second later, an unfinished packet
        let sent: Vec<(u64, ToDisplay)> = [
            (0, Byte(2)),
            (2, Byte(0x9b)),
            (4, Reset),
            (6, Byte(0)),
            (10, Byte(1)),
            (500, Byte(1)),
            (502, Byte(0x9a)),
            (530, Byte(4)),
            (532, Byte(0x81)),
            (534, Byte(0)),
            (536, Byte(0)),
            (538, Byte(0)),
            (560, Byte(2)),
            (562, Byte(0x9b)),
            (564, Byte(2)),
            (1100, Byte(1)),
            (1102, Byte(0x9a)),
            (1130, Byte(5)),
            (1132, Byte(0x9b)),
            (1134, Byte(0x0b)),
            (1136, Byte(b'A')),
            (1138, Byte(b'B')),
            (1140, Byte(b'C')),
            (1700, Byte(3)),
            (1702, Byte(0x9b)),
        ]
        .into_iter()
        .map(|(ms, e)| (ms * CLOCK_HZ / 1000, e))
        .collect();
        let p = packets(&sent);
        let hex: Vec<String> = p.iter().map(Packet::hex).collect();
        assert_eq!(hex, ["9a", "81 00 00 00", "9b 02", "9a", "9b 0b 41 42 43"]);
        assert_eq!((p[0].at_ms, p[0].end_ms, p[0].resets), (500, 502, 1));
        assert_eq!(p[4].tokens(), "5,9b,b,41,42,43");
        assert_eq!(p[4].text().as_deref(), Some("ABC"));
        assert_eq!(p[0].text(), None);
        let b = bursts(&p);
        assert_eq!(b.iter().map(|x| x.len()).collect::<Vec<_>>(), [3, 2]);
        let pre = prelude_of(&p, 0x9b).unwrap();
        assert_eq!(
            pre.iter().map(Packet::hex).collect::<Vec<_>>(),
            ["9a", "81 00 00 00"]
        );
        assert!(prelude_of(&p[3..], 0x9b).is_none());
        // the scan's preparation: the lone byte and the first burst up to its scene
        let pre = prelude_tokens(&sent, 0x9b, 1.0).unwrap();
        assert_eq!(
            pre,
            "2,w1,9b,w1,r,w2,0,w3,1,w489,1,w1,9a,w27,4,w1,81,w1,0,w1,0,w1,0"
        );
        // a page on the way to the first scene is left out, a one-byte command is kept
        let mut early: Vec<(u64, ToDisplay)> = [
            (100, Byte(1)),
            (102, Byte(0x19)),
            (120, Byte(3)),
            (122, Byte(0xaf)),
            (124, Byte(b'A')),
            (126, Byte(b'B')),
        ]
        .into_iter()
        .map(|(ms, e)| (ms * CLOCK_HZ / 1000, e))
        .collect();
        early.extend(sent[5..].iter().copied());
        let pre = prelude_tokens(&early, 0x9b, 1.0).unwrap();
        assert_eq!(pre, "w100,1,w1,19,w397,1,w1,9a,w27,4,w1,81,w1,0,w1,0,w1,0");
        let page = Page {
            at_ms: 0,
            packets: vec![p[1].clone(), p[2].clone()],
        };
        assert_eq!(page.tokens(), "4,81,0,0,0,w22,2,9b,2");
        assert_eq!(page.hex(), "81 00 00 00 / 9b 02");
    }

    /// A display board that takes every byte at once and shows nothing.
    struct Deaf(u64);

    impl Dmd for Deaf {
        const CLOCK_HZ: u64 = 1_000_000;
        const WIDTH: usize = 8;
        fn run(&mut self, cycles: u64) {
            self.0 += cycles;
        }
        fn send(&mut self, _: u8) {}
        fn busy(&self) -> bool {
            false
        }
        fn cycles(&self) -> u64 {
            self.0
        }
        fn set_on_frame(&mut self, _: crate::scan::FrameSink) {}
    }

    /// A main board program written for this test: it sets up the display PIA, then sends a
    /// table of packets for ever, a byte every 1.2 ms, with a 6 s pause where the table says
    /// 0xfe (0xff ends the table).
    fn talking_machine() -> Machine<Deaf> {
        let mut region = vec![0xff; 0x10000];
        let program: [u8; 0x53] = [
            0x8e, 0x0f, 0xff, // LDS #$0fff
            0x7f, 0x2c, 0x01, 0x86, 0xff, 0xb7, 0x2c, 0x00, // port A: all outputs
            0x86, 0x04, 0xb7, 0x2c, 0x01, //
            0x7f, 0x2c, 0x03, 0x86, 0x03, 0xb7, 0x2c, 0x02, // port B: bits 0 and 1 outputs
            0x86, 0x04, 0xb7, 0x2c, 0x03, //
            0xce, 0x81, 0x00, // table: LDX #$8100
            0xa6, 0x00, 0x81, 0xff, 0x27, 0xf7, // next: LDA 0,X; end of table: start again
            0x81, 0xfe, 0x27, 0x12, // pause
            0xb7, 0x2c, 0x00, 0x86, 0x01, 0xb7, 0x2c, 0x02, 0x7f, 0x2c, 0x02, // byte, strobe
            0xc6, 0xc8, 0x5a, 0x26, 0xfd, 0x20, 0x14, // 1.2 ms
            0x86, 0x0f, 0x97, 0x10, // pause: 15 times 0.41 s
            0x86, 0xa0, 0x5f, 0x5a, 0x01, 0x01, 0x26, 0xfb, 0x4a, 0x26, 0xf8, //
            0x7a, 0x00, 0x10, 0x26, 0xf0, //
            0x08, 0x20, 0xcd, // INX; BRA next
        ];
        region[0x8000..0x8000 + program.len()].copy_from_slice(&program);
        let table: &[u8] = &[
            1, 0x9a, 4, 0x81, 0, 0, 0, 2, 0x9b, 5, 0xfe, // clear, prepare, scene 5
            5, 0x9b, 0x0b, b'A', b'B', b'C', 0xfe, // a page with text
            2, 0x9b, 6, 0xfe, 2, 0x9b, 7, 0xfe, 2, 0x9b, 8, 0xfe, 2, 0x9b, 9, 0xfe, 0xff,
        ];
        region[0x8100..0x8100 + table.len()].copy_from_slice(table);
        region[0x80f0] = 0x3b; // RTI
        region[0xfff8..0xfffa].copy_from_slice(&[0x80, 0xf0]);
        region[0xfffe..].copy_from_slice(&[0x80, 0x00]);
        Machine::new(region, Display::De64, Deaf(0))
    }

    #[test]
    fn machine_sends_and_attract_reads() {
        let mut m = talking_machine();
        let pre = prelude(&mut m, 0x9b, 10.0, 0.9).expect("a first scene");
        let bytes: Vec<&str> = pre.split(',').filter(|t| !t.starts_with('w')).collect();
        assert_eq!(bytes, ["1", "9a", "4", "81", "0", "0", "0"]);
        assert!(crate::scan::check_tokens(&pre).is_ok());

        let mut m = talking_machine();
        let a = attract(&mut m, 0x9b, 300.0, 600.0);
        let hex = |v: &[Packet]| v.iter().map(Packet::hex).collect::<Vec<_>>();
        assert_eq!(hex(&a.prelude), ["9a", "81 00 00 00"]);
        assert_eq!(hex(&a.ids), ["9b 05", "9b 06", "9b 07", "9b 08", "9b 09"]);
        assert_eq!(a.pages.len(), 1);
        assert_eq!(a.pages[0].hex(), "9b 0b 41 42 43");
        assert_eq!(a.pages[0].text().as_deref(), Some("ABC"));
        // two rounds and the start of a third are enough: they are the same byte for byte
        assert_eq!(a.end, End::Settled);
        assert!(a.seconds <= 100.5, "{} s", a.seconds);
        // six pauses of 6.1 s and 27 bytes a round, from the first scene on
        let (from, len) = a.cycle_ms.expect("cycle");
        assert!(
            from < 100 && (36_000..38_000).contains(&len),
            "cycle {from} + {len} ms"
        );
    }

    /// Scene packets a given number of ms apart: (scene number, its arguments).
    fn scenes_of(list: &[(u8, Vec<u8>)], step_ms: u64) -> Vec<Packet> {
        list.iter()
            .enumerate()
            .map(|(k, (id, args))| Packet {
                at_ms: k as u64 * step_ms,
                end_ms: k as u64 * step_ms,
                resets: 0,
                span: (0, 0),
                bytes: [&[0x9b, *id][..], args].concat(),
            })
            .collect()
    }

    #[test]
    fn attract_cycle() {
        let found = |l: &[(u8, Vec<u8>)], step_ms| {
            let v = scenes_of(l, step_ms);
            cycle(&v.iter().collect::<Vec<_>>())
        };
        // a boot page, then rounds of six scenes; scene 4 is a page that changes each round
        let mut list: Vec<(u8, Vec<u8>)> = vec![(0x0b, b"V1".to_vec())];
        for n in 0..2 {
            list.extend((1..=6).map(|id| (id, if id == 4 { vec![n] } else { vec![] })));
        }
        // the second round is not known to be over before the third starts
        assert_eq!(found(&list, 6000), None);
        list.push((1, vec![]));
        assert_eq!(found(&list, 6000), Some((6000, 36_000, false)));
        // too fast to be an attract cycle
        assert_eq!(found(&list, 600), None);
        // the same rounds without the changing page: the same byte for byte
        for (id, args) in list.iter_mut().skip(1) {
            if *id == 4 {
                args.clear();
            }
        }
        assert_eq!(found(&list, 6000), Some((6000, 36_000, true)));
        // thirty lines of a message sent under one scene number are one scene, not a cycle
        let lines: Vec<(u8, Vec<u8>)> = (0..30).map(|n| (8, vec![n])).collect();
        assert_eq!(found(&lines, 6000), None);
        // a round made of the same part twice and one more scene: the part is not the round
        let part = || (1..=6).map(|id| (id, vec![]));
        let mut list: Vec<(u8, Vec<u8>)> = vec![(0x0b, b"V1".to_vec())];
        for _ in 0..2 {
            list.extend(part().chain(part()).chain([(9, vec![])]));
        }
        assert_eq!(
            found(&list, 6000),
            None,
            "the part twice at the end, far from power-on"
        );
        list.push((1, vec![]));
        list.push((2, vec![]));
        assert_eq!(found(&list, 6000), Some((6000, 78_000, true)));
    }

    #[test]
    fn rom_layouts() {
        let (a, b) = (vec![1u8; 0x4000], vec![2u8; 0x8000]);
        let r = region("48", &[&a, &b]).unwrap();
        assert_eq!((r[0x3fff], r[0x4000], r[0x8000], r[0xffff]), (0, 1, 2, 2));
        assert!(region("48", &[&a]).is_err());
        assert!(region("x0", &[&a]).is_err());
        assert_eq!(column(0), 1);
        assert_eq!(column(0x08), 4);
    }
}
