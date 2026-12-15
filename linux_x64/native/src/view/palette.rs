//! 外观与调色板编辑器：照网页版 appearance.js 的 editor() 搬过来。
//! 草稿实时预览（直接替换 App::pal），点「保存外观」才写回后端；不保存就关掉会还原。
use super::modal::{Msg, primary, secondary, text_button};
use super::*;
use crate::style::hex as parse_hex;
use iced::alignment::{Horizontal, Vertical};
use iced::widget::{column, row, slider, stack};
use iced::{Gradient, Radians, gradient};
use std::f32::consts::FRAC_PI_2;
use std::ops::RangeInclusive;

pub const NAME: &str = "palette-name";
const HEX: &str = "palette-hex";
const BAD_COLOR: &str = "请输入 #RRGGBB、#RRGGBBAA 或 rgb(0, 128, 255)";
const MAX_STOPS: usize = 128;

const BUILTIN_THEMES: [(&str, &str); 3] = [("aurora", "渐变"), ("light", "浅色"), ("dark", "深色")];

/// appearance.js 的 colors 默认值（渐变主题）。
const DEFAULTS: [(&str, &str); 23] = [
    ("logo-bg", "#83edc5"),
    ("logo-mark", "#112820"),
    ("paper", "#101725"),
    ("sidebar", "#182332"),
    ("surface", "#203041"),
    ("hover", "#304454"),
    ("ink", "#e7f5f0"),
    ("muted", "#acc3c5"),
    ("line", "#45596b"),
    ("accent", "#83edc5"),
    ("accent-soft", "#284b49"),
    ("code", "#132635"),
    ("error", "#ffa8af"),
    ("aurora-1", "#21caa4"),
    ("aurora-2", "#5379ee"),
    ("aurora-3", "#bb63dc"),
    ("shadow-color", "#030914"),
    ("user-bg", "#243948"),
    ("assistant-bg", "#122532"),
    ("selection", "#447c80"),
    ("button-text", "#112820"),
    ("success", "#82e6b6"),
    ("warning", "#efc780"),
];

/// appearance.js 的 labels，顺序即界面顺序。
const LABELS: [(&str, &str); 20] = [
    ("paper", "背景底色"),
    ("sidebar", "侧栏 / 工作区"),
    ("surface", "输入框 / 弹窗"),
    ("hover", "悬停"),
    ("logo-bg", "Logo 背景"),
    ("logo-mark", "Logo 图案"),
    ("ink", "文本颜色"),
    ("muted", "次要文字"),
    ("line", "边框 / 分隔线"),
    ("accent", "强调色"),
    ("accent-soft", "选中背景"),
    ("code", "代码背景"),
    ("error", "错误"),
    ("shadow-color", "阴影 / 遮罩"),
    ("user-bg", "用户消息"),
    ("assistant-bg", "回复消息"),
    ("selection", "文字选区"),
    ("button-text", "主按钮文字"),
    ("success", "成功 / 在线"),
    ("warning", "警告"),
];

struct Range {
    key: &'static str,
    label: &'static str,
    min: f32,
    max: f32,
    default: f32,
    unit: &'static str,
    step: f32,
}

const RANGES: [Range; 7] = [
    Range { key: "panel-opacity", label: "侧栏透明度", min: 25.0, max: 100.0, default: 78.0, unit: "%", step: 1.0 },
    Range { key: "surface-opacity", label: "输入 / 弹窗透明度", min: 25.0, max: 100.0, default: 86.0, unit: "%", step: 1.0 },
    Range { key: "message-opacity", label: "消息背景透明度", min: 0.0, max: 100.0, default: 66.0, unit: "%", step: 1.0 },
    Range { key: "border-opacity", label: "边框透明度", min: 0.0, max: 100.0, default: 55.0, unit: "%", step: 1.0 },
    Range { key: "aurora-opacity", label: "渐变强度", min: 0.0, max: 100.0, default: 42.0, unit: "%", step: 1.0 },
    Range { key: "motion-speed", label: "动画速度", min: 50.0, max: 200.0, default: 100.0, unit: "%", step: 5.0 },
    Range { key: "gradient-angle", label: "渐变角度", min: 0.0, max: 360.0, default: 135.0, unit: "°", step: 1.0 },
];

/// stash() 快照要带走的数值项（window-opacity 是原生窗口用的，编辑器不展示但要原样保留）。
const SNAPSHOT_KEYS: [&str; 9] = [
    "panel-opacity",
    "surface-opacity",
    "message-opacity",
    "border-opacity",
    "aurora-opacity",
    "motion-speed",
    "gradient-angle",
    "blur",
    "window-opacity",
];

#[derive(Debug, Clone, Copy, PartialEq)]
pub enum Slot {
    Color(&'static str),
    Stop(usize),
}

#[derive(Debug, Clone)]
pub enum PMsg {
    Theme(String),
    Pick(Slot),
    Hex(String),
    HexSubmit,
    Paste(String),
    PasteClip,
    Copy,
    Hsv(usize, f32),
    Alpha(f32),
    RemoveStop,
    AddStop,
    Range(&'static str, f32),
    Blur(bool),
    New,
    Name(String),
    Create,
    CancelName,
    Delete,
    Reset,
    Undo,
    Save,
    Saved(u64, Result<Value, String>),
}

pub struct Palette {
    original: Value,
    pub(super) draft: Value,
    pick: Option<Slot>,
    hex: String,
    hsv: [f32; 3],
    naming: Option<String>,
    confirm: bool,
    saving: bool,
    dirty: bool,
}

fn pm(msg: PMsg) -> Message {
    Message::Modal(Msg::Palette(msg))
}

// ---------- 数据：preset / normalize / stash / select ----------

fn preset(id: &str) -> Value {
    let mut colors: serde_json::Map<String, Value> = DEFAULTS.iter().map(|(k, v)| (k.to_string(), json!(v))).collect();
    let (over, aurora): (&[(&str, &str)], f32) = match id {
        "light" => (
            &[
                ("paper", "#f4f5f7"),
                ("sidebar", "#f3f5f7"),
                ("surface", "#ffffff"),
                ("hover", "#e6ebef"),
                ("ink", "#233141"),
                ("muted", "#536674"),
                ("line", "#aebcc8"),
                ("accent", "#2b6870"),
                ("accent-soft", "#d8ebeb"),
                ("code", "#edf1f3"),
                ("error", "#a13949"),
                ("user-bg", "#e4ecf2"),
                ("assistant-bg", "#f7fafc"),
                ("button-text", "#ffffff"),
                ("success", "#256d5c"),
                ("warning", "#8d6016"),
                ("selection", "#c2e8df"),
            ],
            12.0,
        ),
        "dark" => (
            &[
                ("paper", "#171d25"),
                ("sidebar", "#1c2531"),
                ("surface", "#242f3d"),
                ("hover", "#354353"),
                ("ink", "#e3eaf2"),
                ("muted", "#a7b6c8"),
                ("accent", "#94bce5"),
                ("button-text", "#142132"),
            ],
            8.0,
        ),
        _ => (&[], 42.0),
    };
    for (k, v) in over {
        colors.insert(k.to_string(), json!(v));
    }
    let accent = colors["accent"].clone();
    let button_text = colors["button-text"].clone();
    colors.insert("logo-bg".into(), accent);
    colors.insert("logo-mark".into(), button_text);
    let mut out = json!({"theme": id, "colors": colors, "blur": 1});
    for r in &RANGES {
        out[r.key] = json!(r.default);
    }
    out["aurora-opacity"] = json!(aurora);
    normalize(&mut out);
    out
}

/// appearance.js 的 normalize()，另外把缺的颜色和数值补齐，编辑器里每一项都有值。
fn normalize(v: &mut Value) {
    if !v["colors"].is_object() {
        v["colors"] = json!({});
    }
    let accent = v["colors"]["accent"].as_str().unwrap_or("#83edc5").to_string();
    let button_text = v["colors"]["button-text"].as_str().unwrap_or("#112820").to_string();
    for (k, d) in DEFAULTS {
        if v["colors"][k].as_str().and_then(parse_hex).is_none() {
            v["colors"][k] = json!(match k {
                "logo-bg" => accent.as_str(),
                "logo-mark" => button_text.as_str(),
                _ => d,
            });
        }
    }
    if !v["gradients"].is_array() {
        let stops: Vec<Value> = (1..=3).map(|i| v["colors"][format!("aurora-{i}")].clone()).collect();
        v["gradients"] = Value::Array(stops);
    }
    for r in &RANGES {
        if !v[r.key].is_number() {
            v[r.key] = json!(r.default);
        }
    }
    let blur = v["blur"].as_f64().unwrap_or(1.0) > 0.0;
    v["blur"] = json!(blur as u8);
}

fn normalize_root(v: &mut Value) {
    normalize(v);
    if !v["theme"].is_string() {
        v["theme"] = json!("aurora");
    }
    if !v["builtins"].is_object() {
        v["builtins"] = json!({});
    }
    for k in ["customThemes", "hiddenThemes"] {
        if !v[k].is_array() {
            v[k] = json!([]);
        }
    }
}

fn theme_of(d: &Value) -> String {
    d["theme"].as_str().unwrap_or("aurora").to_string()
}

fn stash(d: &mut Value) {
    let theme = theme_of(d);
    let mut snap = json!({"theme": theme, "colors": d["colors"].clone(), "gradients": d["gradients"].clone()});
    for k in SNAPSHOT_KEYS {
        if !d[k].is_null() {
            snap[k] = d[k].clone();
        }
    }
    let custom = d["customThemes"].as_array_mut().and_then(|a| a.iter_mut().find(|t| t["id"] == theme.as_str()));
    match custom {
        Some(item) => item["appearance"] = snap,
        None => d["builtins"][theme.as_str()] = snap,
    }
}

fn select(d: &Value, id: &str) -> Value {
    let saved = d["customThemes"]
        .as_array()
        .and_then(|a| a.iter().find(|t| t["id"] == id))
        .map(|t| t["appearance"].clone())
        .filter(Value::is_object)
        .or_else(|| Some(d["builtins"][id].clone()).filter(Value::is_object))
        .unwrap_or_else(|| preset(id));
    let mut out = saved;
    out["theme"] = json!(id);
    for k in ["builtins", "hiddenThemes", "customThemes"] {
        out[k] = d[k].clone();
    }
    normalize_root(&mut out);
    out
}

fn all_themes(d: &Value) -> Vec<(String, String)> {
    let hidden: Vec<&str> = d["hiddenThemes"].as_array().map(|v| v.iter().filter_map(Value::as_str).collect()).unwrap_or_default();
    let mut out: Vec<(String, String)> =
        BUILTIN_THEMES.iter().filter(|(id, _)| !hidden.contains(id)).map(|(id, l)| (id.to_string(), crate::i18n::tr(l).to_string())).collect();
    for item in d["customThemes"].as_array().into_iter().flatten() {
        if let (Some(id), Some(name)) = (item["id"].as_str(), item["name"].as_str()) {
            out.push((id.to_string(), name.to_string()));
        }
    }
    out
}

fn slot_get(d: &Value, s: Slot) -> String {
    let v = match s {
        Slot::Color(k) => &d["colors"][k],
        Slot::Stop(i) => &d["gradients"][i],
    };
    v.as_str().unwrap_or("#000000").to_lowercase()
}

fn slot_set(d: &mut Value, s: Slot, c: &str) {
    match s {
        Slot::Color(k) => d["colors"][k] = json!(c),
        Slot::Stop(i) => {
            if let Some(a) = d["gradients"].as_array_mut().filter(|a| i < a.len()) {
                a[i] = json!(c);
            }
        }
    }
}

fn base36(mut n: u128) -> String {
    let digits = b"0123456789abcdefghijklmnopqrstuvwxyz";
    let mut out = Vec::new();
    loop {
        out.push(digits[(n % 36) as usize]);
        n /= 36;
        if n == 0 {
            break;
        }
    }
    out.reverse();
    String::from_utf8(out).unwrap_or_default()
}

// ---------- 颜色换算 ----------

fn rgb(s: &str) -> (u8, u8, u8) {
    let c = parse_hex(s).unwrap_or(Color::BLACK);
    ((c.r * 255.0).round() as u8, (c.g * 255.0).round() as u8, (c.b * 255.0).round() as u8)
}

fn alpha_suffix(s: &str) -> &str {
    if s.len() == 9 { &s[7..] } else { "" }
}

fn alpha_pct(s: &str) -> f32 {
    u8::from_str_radix(alpha_suffix(s), 16).map(|b| (b as f32 * 100.0 / 255.0).round()).unwrap_or(100.0)
}

fn hex_rgb((r, g, b): (u8, u8, u8)) -> String {
    format!("#{r:02x}{g:02x}{b:02x}")
}

fn to_hsv((r, g, b): (u8, u8, u8)) -> [f32; 3] {
    let (r, g, b) = (r as f32 / 255.0, g as f32 / 255.0, b as f32 / 255.0);
    let max = r.max(g).max(b);
    let d = max - r.min(g).min(b);
    let h = if d == 0.0 {
        0.0
    } else if max == r {
        60.0 * ((g - b) / d).rem_euclid(6.0)
    } else if max == g {
        60.0 * ((b - r) / d + 2.0)
    } else {
        60.0 * ((r - g) / d + 4.0)
    };
    let s = if max == 0.0 { 0.0 } else { d / max };
    [h.round(), (s * 100.0).round(), (max * 100.0).round()]
}

fn from_hsv([h, s, v]: [f32; 3]) -> (u8, u8, u8) {
    let (s, v) = (s / 100.0, v / 100.0);
    let c = v * s;
    let hp = (h.rem_euclid(360.0)) / 60.0;
    let x = c * (1.0 - (hp % 2.0 - 1.0).abs());
    let (r, g, b) = match hp as u32 {
        0 => (c, x, 0.0),
        1 => (x, c, 0.0),
        2 => (0.0, c, x),
        3 => (0.0, x, c),
        4 => (x, 0.0, c),
        _ => (c, 0.0, x),
    };
    let m = v - c;
    let f = |u: f32| ((u + m) * 255.0).round().clamp(0.0, 255.0) as u8;
    (f(r), f(g), f(b))
}

fn rgb_color((r, g, b): (u8, u8, u8)) -> Color {
    Color::from_rgb8(r, g, b)
}

/// appearance.js 的 parse()：#RRGGBB 保留原透明度；也认 rgb(…) 和「r, g, b」。
fn parse(text: &str, current: &str) -> Option<String> {
    let t = text.trim();
    let keep = alpha_suffix(current);
    if let Some(h) = t.strip_prefix('#') {
        if (h.len() == 6 || h.len() == 8) && h.chars().all(|c| c.is_ascii_hexdigit()) {
            let h = h.to_lowercase();
            return Some(if h.len() == 6 { format!("#{h}{keep}") } else { format!("#{h}") });
        }
        return None;
    }
    let lower = t.to_lowercase();
    let inner = match lower.strip_prefix("rgb(").and_then(|s| s.strip_suffix(')')) {
        Some(s) => s.to_string(),
        None if t.chars().all(|c| c.is_ascii_digit() || c == ',' || c == '，' || c.is_whitespace()) => lower.clone(),
        None => return None,
    };
    let nums: Vec<&str> = inner.split(|c: char| c == ',' || c == '，' || c.is_whitespace()).filter(|s| !s.is_empty()).collect();
    if nums.len() != 3 {
        return None;
    }
    let mut out = [0u8; 3];
    for (slot, n) in out.iter_mut().zip(&nums) {
        if n.len() > 3 {
            return None;
        }
        *slot = n.parse::<u16>().ok().filter(|v| *v <= 255)? as u8;
    }
    Some(format!("{}{keep}", hex_rgb((out[0], out[1], out[2]))))
}

impl Palette {
    pub fn new(appearance: &Value) -> Self {
        let mut draft = appearance.clone();
        normalize_root(&mut draft);
        stash(&mut draft);
        Self {
            original: draft.clone(),
            draft,
            pick: None,
            hex: String::new(),
            hsv: [0.0; 3],
            naming: None,
            confirm: false,
            saving: false,
            dirty: false,
        }
    }

    fn current(&self) -> String {
        self.pick.map(|s| slot_get(&self.draft, s)).unwrap_or_default()
    }

    fn load_pick(&mut self) {
        let c = self.current();
        self.hsv = to_hsv(rgb(&c));
        self.hex = c;
    }

    fn set(&mut self, c: String, rehsv: bool) {
        let Some(s) = self.pick else { return };
        slot_set(&mut self.draft, s, &c);
        if rehsv {
            self.hsv = to_hsv(rgb(&c));
        }
        self.hex = c;
        self.dirty = true;
    }

    fn switch(&mut self, next: Value) {
        self.draft = next;
        self.pick = None;
        self.confirm = false;
        self.naming = None;
        self.dirty = true;
    }
}

// ---------- 状态更新 ----------

impl App {
    pub fn palette_update(&mut self, msg: PMsg) -> Task<Message> {
        let seq = self.modal_seq;
        if let PMsg::Saved(s, r) = msg {
            let live = s == seq;
            if let Some(pl) = self.palette_mut().filter(|_| live) {
                pl.saving = false;
                if r.is_ok() {
                    pl.original = pl.draft.clone();
                    pl.dirty = false;
                }
            }
            return match r {
                Ok(_) => self.flash(crate::i18n::tr("外观已保存").into(), 1600),
                Err(e) => self.notify(e),
            };
        }
        let Some(pl) = self.palette_mut() else { return Task::none() };
        let mut repaint = true;
        let mut toast: Option<String> = None;
        let mut task = Task::none();
        match msg {
            PMsg::Saved(..) => unreachable!(),
            PMsg::Theme(id) => {
                if theme_of(&pl.draft) == id {
                    repaint = false;
                } else {
                    stash(&mut pl.draft);
                    let next = select(&pl.draft, &id);
                    pl.switch(next);
                }
            }
            PMsg::Pick(s) => {
                repaint = false;
                if pl.pick == Some(s) {
                    pl.pick = None;
                } else {
                    pl.pick = Some(s);
                    pl.load_pick();
                }
            }
            PMsg::Hex(v) => match parse(&v, &pl.current()) {
                Some(c) => {
                    pl.set(c, true);
                    pl.hex = v;
                }
                None => {
                    pl.hex = v;
                    repaint = false;
                }
            },
            PMsg::HexSubmit => match parse(&pl.hex.clone(), &pl.current()) {
                Some(c) => pl.set(c, true),
                None => {
                    toast = Some(crate::i18n::tr(BAD_COLOR).into());
                    pl.hex = pl.current();
                    repaint = false;
                }
            },
            PMsg::Paste(text) => match parse(&text, &pl.current()) {
                Some(c) => pl.set(c, true),
                None => {
                    toast = Some(crate::i18n::tr(BAD_COLOR).into());
                    repaint = false;
                }
            },
            PMsg::PasteClip => {
                repaint = false;
                task = iced::clipboard::read().map(|s| pm(PMsg::Paste(s.unwrap_or_default())));
            }
            PMsg::Copy => {
                repaint = false;
                let (r, g, b) = rgb(&pl.current());
                let text = format!("rgb({r}, {g}, {b})");
                toast = Some(localized!("已复制 {text}", "Copied {text}", "{text} をコピーしました", "Скопировано: {text}"));
                task = iced::clipboard::write(text);
            }
            PMsg::Hsv(i, v) => {
                pl.hsv[i] = v;
                let cur = pl.current();
                let c = format!("{}{}", hex_rgb(from_hsv(pl.hsv)), alpha_suffix(&cur));
                pl.set(c, false);
            }
            PMsg::Alpha(v) => {
                let cur = pl.current();
                let byte = (v * 255.0 / 100.0).round() as u8;
                let tail = if byte == 255 { String::new() } else { format!("{byte:02x}") };
                pl.set(format!("{}{tail}", &cur[..7.min(cur.len())]), false);
            }
            PMsg::RemoveStop => {
                if let (Some(Slot::Stop(i)), Some(a)) = (pl.pick, pl.draft["gradients"].as_array_mut()) {
                    if i < a.len() {
                        a.remove(i);
                    }
                    pl.pick = None;
                    pl.dirty = true;
                }
            }
            PMsg::AddStop => {
                let accent = pl.draft["colors"]["accent"].clone();
                match pl.draft["gradients"].as_array_mut() {
                    Some(a) if a.len() >= MAX_STOPS => {
                        toast = Some(localized!("最多支持 {MAX_STOPS} 色", "Up to {MAX_STOPS} colors", "最大 {MAX_STOPS} 色", "До {MAX_STOPS} цветов"));
                        repaint = false;
                    }
                    Some(a) => {
                        a.push(accent);
                        let i = a.len() - 1;
                        pl.pick = Some(Slot::Stop(i));
                        pl.load_pick();
                        pl.dirty = true;
                    }
                    None => repaint = false,
                }
            }
            PMsg::Range(k, v) => {
                pl.draft[k] = json!(v);
                pl.dirty = true;
            }
            PMsg::Blur(on) => {
                pl.draft["blur"] = json!(on as u8);
                pl.dirty = true;
                repaint = false;
            }
            PMsg::New => {
                repaint = false;
                pl.naming = Some(crate::i18n::tr("我的主题").into());
                pl.confirm = false;
                task = operation::focus(Id::new(NAME)).chain(operation::select_all(Id::new(NAME)));
            }
            PMsg::Name(s) => {
                repaint = false;
                pl.naming = Some(s.chars().take(40).collect());
            }
            PMsg::CancelName => {
                repaint = false;
                pl.naming = None;
            }
            PMsg::Create => {
                let name = pl.naming.as_deref().unwrap_or("").trim().to_string();
                let count = pl.draft["customThemes"].as_array().map_or(0, Vec::len);
                if name.is_empty() {
                    toast = Some(crate::i18n::tr("主题名称不能为空").into());
                    repaint = false;
                } else if count >= 50 {
                    toast = Some(crate::i18n::tr("自定义主题最多 50 个").into());
                    repaint = false;
                } else {
                    stash(&mut pl.draft);
                    let ms = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map_or(0, |d| d.as_millis());
                    let id = format!("custom:{}", base36(ms));
                    if let Some(a) = pl.draft["customThemes"].as_array_mut() {
                        a.push(json!({"id": id, "name": name, "appearance": preset("aurora")}));
                    }
                    let next = select(&pl.draft, &id);
                    pl.switch(next);
                }
            }
            PMsg::Delete => {
                let all = all_themes(&pl.draft);
                if !pl.confirm {
                    pl.confirm = true;
                    repaint = false;
                } else if all.len() <= 1 {
                    pl.confirm = false;
                    toast = Some(crate::i18n::tr("至少保留一个主题").into());
                    repaint = false;
                } else {
                    let id = theme_of(&pl.draft);
                    if id.starts_with("custom:") {
                        if let Some(a) = pl.draft["customThemes"].as_array_mut() {
                            a.retain(|t| t["id"] != id.as_str());
                        }
                    } else {
                        if let Some(a) = pl.draft["hiddenThemes"].as_array_mut() {
                            a.push(json!(id));
                        }
                        if let Some(b) = pl.draft["builtins"].as_object_mut() {
                            b.remove(&id);
                        }
                    }
                    let first = all_themes(&pl.draft).first().map(|t| t.0.clone()).unwrap_or_else(|| "aurora".into());
                    let next = select(&pl.draft, &first);
                    pl.switch(next);
                }
            }
            PMsg::Reset => {
                stash(&mut pl.draft);
                if let Some(a) = pl.draft["hiddenThemes"].as_array_mut() {
                    a.retain(|t| t != "aurora");
                }
                pl.draft["builtins"]["aurora"] = preset("aurora");
                let next = select(&pl.draft, "aurora");
                pl.switch(next);
            }
            PMsg::Undo => {
                let next = pl.original.clone();
                pl.switch(next);
                pl.dirty = false;
            }
            PMsg::Save => {
                repaint = false;
                if !pl.saving {
                    stash(&mut pl.draft);
                    pl.saving = true;
                    let body = pl.draft.clone();
                    task = self.post_modal("appearance", body, |s, r| Msg::Palette(PMsg::Saved(s, r)), seq);
                }
            }
        }
        if repaint {
            self.preview_palette();
        }
        match toast {
            Some(text) => Task::batch([task, self.flash(text, 2400)]),
            None => task,
        }
    }

    pub(super) fn preview_palette(&mut self) {
        if let Some(pal) = self.palette_mut().map(|pl| Pal::from_appearance(&pl.draft)) {
            self.apply_pal(pal);
        }
    }

    // ---------- 视图 ----------

    pub(super) fn palette_pane<'a>(&'a self, pl: &'a Palette) -> El<'a> {
        let p = self.pal;
        let d = &pl.draft;
        let active = theme_of(d);

        // 主题：当前项后面跟「删除」，最后一个「+」。
        let mut chips: Vec<El<'a>> = Vec::new();
        for (id, label) in all_themes(d) {
            let on = id == active;
            chips.push(
                button(t(label, 11.0, 17.6))
                    .padding([7, 13])
                    .style(bstyle(
                        p,
                        on.then_some(p.accent_soft),
                        Some(if on { p.accent_soft } else { p.hover }),
                        if on { p.accent } else { p.ink },
                        if on { p.accent } else { p.ink },
                        Some(if on { p.accent } else { p.line }),
                        6.0,
                    ))
                    .on_press(pm(PMsg::Theme(id)))
                    .into(),
            );
            if on {
                let label = if pl.confirm { crate::i18n::tr("确认删除？") } else { crate::i18n::tr("删除") };
                chips.push(
                    button(t(label, 11.0, 17.6))
                        .padding([7, 10])
                        .style(bstyle(p, None, Some(p.hover), if pl.confirm { p.error } else { p.muted }, p.error, None, 6.0))
                        .on_press(pm(PMsg::Delete))
                        .into(),
                );
            }
        }
        chips.push(
            button(row![ico("plus", p.ink, 14.0), t(crate::i18n::tr("新建主题"), 11.0, 17.6)].spacing(6).align_y(Alignment::Center))
                .padding([7, 12])
                .style(bstyle(p, None, Some(p.hover), p.ink, p.ink, Some(p.line), 6.0))
                .on_press(pm(PMsg::New))
                .into(),
        );
        let mut col = Column::new()
            .push(t(crate::i18n::tr("主题"), 12.0, 19.2).font(MEDIUM).color(p.ink))
            .push(gap(10.0))
            .push(iced::widget::Row::with_children(chips).spacing(8).wrap().vertical_spacing(8));
        if let Some(name) = &pl.naming {
            col = col.push(gap(12.0)).push(
                row![
                    text_input(crate::i18n::tr("主题名称"), name)
                        .id(Id::new(NAME))
                        .on_input(|s| pm(PMsg::Name(s)))
                        .on_submit(pm(PMsg::Create))
                        .size(12)
                        .padding([9, 12])
                        .style(field_input(p))
                        .width(Fill),
                    secondary(p, crate::i18n::tr("取消"), Some(pm(PMsg::CancelName))),
                    primary(p, crate::i18n::tr("创建"), Some(pm(PMsg::Create))),
                ]
                .spacing(8)
                .align_y(Alignment::Center),
            );
        }

        // 配色：两列色块，点开的那格下面展开取色器。
        let colors: Vec<(String, Slot)> = LABELS.iter().map(|(k, l)| (crate::i18n::tr(l).to_string(), Slot::Color(k))).collect();
        col = col.push(gap(26.0)).push(t(crate::i18n::tr("配色"), 12.0, 19.2).font(MEDIUM).color(p.ink)).push(gap(10.0)).push(self.swatch_grid(pl, colors));

        let stops: Vec<(String, Slot)> =
            (0..d["gradients"].as_array().map_or(0, Vec::len)).map(|i| (localized!("渐变 {}", "Stop {}", "分岐点 {}", "Цвет {}", i + 1), Slot::Stop(i))).collect();
        col = col
            .push(gap(26.0))
            .push(
                row![
                    t(crate::i18n::tr("渐变"), 12.0, 19.2).font(MEDIUM).color(p.ink),
                    space::horizontal(),
                    text_button(p, crate::i18n::tr("添加渐变色"), Some(pm(PMsg::AddStop))),
                ]
                .align_y(Alignment::Center),
            )
            .push(gap(8.0));
        col = if stops.is_empty() {
            col.push(t(crate::i18n::tr("没有渐变色，背景只用底色。"), 11.0, 17.6).color(p.muted))
        } else {
            col.push(self.swatch_grid(pl, stops))
        };

        // 透明与光感
        col = col.push(gap(26.0)).push(t(crate::i18n::tr("透明与光感"), 12.0, 19.2).font(MEDIUM).color(p.ink)).push(gap(12.0));
        for r in &RANGES {
            let v = d[r.key].as_f64().unwrap_or(r.default as f64) as f32;
            let key = r.key;
            col = col.push(
                row![
                    container(t(crate::i18n::tr(r.label), 11.0, 17.6).color(p.ink)).width(132),
                    slider(r.min..=r.max, v.clamp(r.min, r.max), move |x| pm(PMsg::Range(key, x))).step(r.step).height(18).style(range_style(p)),
                    container(t(format!("{}{}", v.round(), r.unit), 10.0, 16.0).font(MONO).color(p.muted)).width(46).align_x(Horizontal::Right),
                ]
                .spacing(12)
                .align_y(Alignment::Center),
            );
            col = col.push(gap(10.0));
        }
        let blur = d["blur"].as_f64().unwrap_or(1.0) > 0.0;
        col = col
            .push(
                row![
                    container(t(crate::i18n::tr("玻璃模糊"), 11.0, 17.6).color(p.ink)).width(132),
                    crate::anim::switch(blur).on_toggle(|b| pm(PMsg::Blur(b))).size(18.0),
                ]
                .spacing(12)
                .align_y(Alignment::Center),
            )
            .push(gap(10.0))
            .push(t(crate::i18n::tr("玻璃模糊只影响网页版弹窗背后的内容。动画速度为 100% 时使用默认速度。"), 10.0, 16.0).color(p.muted));

        // 操作
        let status = if pl.saving {
            crate::i18n::tr("保存中…")
        } else if pl.dirty {
            crate::i18n::tr("有未保存的修改，关掉窗口会还原")
        } else {
            ""
        };
        col = col.push(gap(24.0)).push(hline(p.line)).push(gap(16.0)).push(
            row![
                t(status, 10.0, 16.0).color(if pl.dirty { p.warning } else { p.muted }),
                space::horizontal(),
                secondary(p, crate::i18n::tr("恢复渐变"), Some(pm(PMsg::Reset))),
                secondary(p, crate::i18n::tr("撤销修改"), pl.dirty.then(|| pm(PMsg::Undo))),
                primary(p, crate::i18n::tr("保存外观"), (!pl.saving).then(|| pm(PMsg::Save))),
            ]
            .spacing(10)
            .align_y(Alignment::Center),
        );
        col.into()
    }

    fn swatch_grid<'a>(&'a self, pl: &'a Palette, items: Vec<(String, Slot)>) -> El<'a> {
        let mut col = Column::new().spacing(8);
        for pair in items.chunks(2) {
            let mut cells: Vec<El<'a>> = pair.iter().map(|(label, slot)| self.swatch_cell(pl, label.clone(), *slot)).collect();
            if cells.len() == 1 {
                cells.push(Space::new().width(Fill).into());
            }
            col = col.push(iced::widget::Row::with_children(cells).spacing(8));
            if let Some((label, slot)) = pair.iter().find(|(_, s)| pl.pick == Some(*s)) {
                col = col.push(self.picker(pl, label.clone(), *slot));
            }
        }
        col.into()
    }

    fn swatch_cell<'a>(&'a self, pl: &'a Palette, label: String, slot: Slot) -> El<'a> {
        let p = self.pal;
        let value = slot_get(&pl.draft, slot);
        let c = parse_hex(&value).unwrap_or(Color::BLACK);
        let on = pl.pick == Some(slot);
        let sw = container(Space::new()).width(24).height(24).style(boxed(Some(c), Some(alpha(p.ink, 0.22)), 6.0));
        button(
            row![sw, column![t(label, 11.0, 16.0).color(p.ink), t(value, 10.0, 14.0).font(MONO).color(p.muted)].spacing(1)]
                .spacing(10)
                .align_y(Alignment::Center),
        )
        .padding([7, 9])
        .width(Fill)
        .style(bstyle(
            p,
            on.then_some(p.accent_soft),
            Some(if on { p.accent_soft } else { p.hover }),
            p.ink,
            p.ink,
            Some(if on { p.accent } else { alpha(p.line, 0.7) }),
            8.0,
        ))
        .on_press(pm(PMsg::Pick(slot)))
        .into()
    }

    fn picker<'a>(&'a self, pl: &'a Palette, label: String, slot: Slot) -> El<'a> {
        let p = self.pal;
        let cur = pl.current();
        let c = parse_hex(&cur).unwrap_or(Color::BLACK);
        let (r, g, b) = rgb(&cur);
        let a = alpha_pct(&cur);
        let [h, s, v] = pl.hsv;
        let mut tools = row![text_button(p, crate::i18n::tr("复制 RGB"), Some(pm(PMsg::Copy))), text_button(p, crate::i18n::tr("粘贴"), Some(pm(PMsg::PasteClip)))].spacing(4);
        if matches!(slot, Slot::Stop(_)) {
            tools = tools.push(
                button(t(crate::i18n::tr("移除"), 11.0, 17.6))
                    .padding([4, 6])
                    .style(bstyle(p, None, Some(p.hover), p.error, p.error, None, 4.0))
                    .on_press(pm(PMsg::RemoveStop)),
            );
        }
        let head = row![
            container(Space::new()).width(40).height(40).style(boxed(Some(c), Some(alpha(p.ink, 0.22)), 8.0)),
            column![
                t(label, 13.0, 18.2).font(MEDIUM).color(p.ink),
                t(localized!("rgb({r}, {g}, {b}) · 不透明度 {a}%", "rgb({r}, {g}, {b}) · Opacity {a}%", "rgb({r}, {g}, {b}) · 不透明度 {a}%", "rgb({r}, {g}, {b}) · Непрозрачность {a}%"), 10.0, 16.0).font(MONO).color(p.muted),
            ]
            .spacing(2),
            space::horizontal(),
            tools,
        ]
        .spacing(12)
        .align_y(Alignment::Center);
        let hex_input = text_input(BAD_COLOR.trim_start_matches("请输入 "), &pl.hex)
            .id(Id::new(HEX))
            .on_input(|x| pm(PMsg::Hex(x)))
            .on_submit(pm(PMsg::HexSubmit))
            .on_paste(|x| pm(PMsg::Paste(x)))
            .size(12)
            .padding([9, 12])
            .font(MONO)
            .style(field_input(p));
        let hue: Vec<Color> = (0..=6).map(|i| rgb_color(from_hsv([i as f32 * 60.0, 100.0, 100.0]))).collect();
        let sat = vec![rgb_color(from_hsv([h, 0.0, v])), rgb_color(from_hsv([h, 100.0, v]))];
        let val = vec![Color::BLACK, rgb_color(from_hsv([h, s, 100.0]))];
        let opa = vec![Color { a: 0.0, ..c }, Color { a: 1.0, ..c }];
        let body = column![
            head,
            gap(14.0),
            hex_input,
            gap(16.0),
            track(p, crate::i18n::tr("色相"), hue, 0.0..=360.0, h, |x| pm(PMsg::Hsv(0, x)), format!("{h:.0}°")),
            gap(10.0),
            track(p, crate::i18n::tr("饱和度"), sat, 0.0..=100.0, s, |x| pm(PMsg::Hsv(1, x)), format!("{s:.0}%")),
            gap(10.0),
            track(p, crate::i18n::tr("明度"), val, 0.0..=100.0, v, |x| pm(PMsg::Hsv(2, x)), format!("{v:.0}%")),
            gap(10.0),
            track(p, crate::i18n::tr("不透明度"), opa, 0.0..=100.0, a, |x| pm(PMsg::Alpha(x)), format!("{a:.0}%")),
        ];
        container(body).padding(16).width(Fill).style(boxed(Some(p.surface), Some(p.line), 10.0)).into()
    }
}

/// 取色滑条：底下一条渐变色带，上面叠一个透明轨道的滑块。
fn track<'a>(
    p: Pal,
    label: &'a str,
    colors: Vec<Color>,
    range: RangeInclusive<f32>,
    v: f32,
    on: impl Fn(f32) -> Message + 'a,
    value: String,
) -> El<'a> {
    let n = colors.len().max(2) - 1;
    let grad = colors
        .iter()
        .enumerate()
        .take(8)
        .fold(gradient::Linear::new(Radians(FRAC_PI_2)), |g, (i, c)| g.add_stop(i as f32 / n as f32, *c));
    let line = alpha(p.ink, 0.18);
    let bar = container(Space::new()).width(Fill).height(10).style(move |_| container::Style {
        background: Some(Background::Gradient(Gradient::Linear(grad))),
        border: Border { color: line, width: 1.0, radius: 5.0.into() },
        ..Default::default()
    });
    let (lo, hi) = (*range.start(), *range.end());
    let knob = slider(range, v.clamp(lo, hi), on).step(1.0_f32).height(20).style(move |_, status| slider::Style {
        rail: slider::Rail {
            backgrounds: (Color::TRANSPARENT.into(), Color::TRANSPARENT.into()),
            width: 10.0,
            border: Border::default(),
        },
        handle: slider::Handle {
            shape: slider::HandleShape::Circle { radius: if matches!(status, slider::Status::Active) { 8.0 } else { 9.0 } },
            background: Color::WHITE.into(),
            border_width: 2.0,
            border_color: Color::from_rgba8(10, 14, 20, 0.55),
        },
    });
    row![
        container(t(label, 11.0, 17.6).color(p.muted)).width(56),
        stack![container(bar).width(Fill).height(20).align_y(Vertical::Center), knob].width(Fill),
        container(t(value, 10.0, 16.0).font(MONO).color(p.muted)).width(44).align_x(Horizontal::Right),
    ]
    .spacing(12)
    .align_y(Alignment::Center)
    .into()
}

fn range_style(p: Pal) -> impl Fn(&Theme, slider::Status) -> slider::Style {
    move |_, status| slider::Style {
        rail: slider::Rail {
            backgrounds: (p.accent.into(), alpha(p.line, 0.8).into()),
            width: 4.0,
            border: Border { radius: 2.0.into(), ..Default::default() },
        },
        handle: slider::Handle {
            shape: slider::HandleShape::Circle { radius: if matches!(status, slider::Status::Active) { 7.0 } else { 8.0 } },
            background: p.accent.into(),
            border_width: 2.0,
            border_color: p.paper,
        },
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parse_keeps_alpha_and_reads_rgb() {
        assert_eq!(parse("#AABBCC", "#11223380").as_deref(), Some("#aabbcc80"));
        assert_eq!(parse("#aabbcc40", "#112233").as_deref(), Some("#aabbcc40"));
        assert_eq!(parse("rgb(0, 128, 255)", "#112233").as_deref(), Some("#0080ff"));
        assert_eq!(parse("12，34，56", "#112233cc").as_deref(), Some("#0c2238cc"));
        assert_eq!(parse("256,0,0", "#112233"), None);
        assert_eq!(parse("red", "#112233"), None);
    }

    #[test]
    fn hsv_round_trip() {
        for c in [(131, 237, 197), (16, 23, 37), (255, 255, 255), (0, 0, 0), (187, 99, 220)] {
            let back = from_hsv(to_hsv(c));
            assert!((back.0 as i16 - c.0 as i16).abs() <= 3 && (back.1 as i16 - c.1 as i16).abs() <= 3 && (back.2 as i16 - c.2 as i16).abs() <= 3, "{c:?} -> {back:?}");
        }
    }

    #[test]
    fn stash_select_and_delete_flow() {
        let mut d = json!({"theme": "aurora"});
        normalize_root(&mut d);
        d["colors"]["accent"] = json!("#123456");
        stash(&mut d);
        let light = select(&d, "light");
        assert_eq!(light["colors"]["paper"], "#f4f5f7");
        assert_eq!(light["builtins"]["aurora"]["colors"]["accent"], "#123456");
        let back = select(&light, "aurora");
        assert_eq!(back["colors"]["accent"], "#123456");
        assert_eq!(base36(35), "z");
    }
}
