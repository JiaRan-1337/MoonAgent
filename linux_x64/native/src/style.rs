//! 配色直接取自工作台外观设置（appearance.colors），和网页版保持同一身份。
use iced::{Color, Theme};
use serde_json::Value;

/// 原生端最多渲染的渐变色数（网页版上限 128，超出部分仍会保存）。
pub const GRAD_SLOTS: usize = 16;

#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Pal {
    pub paper: Color,
    pub sidebar: Color,
    pub surface: Color,
    pub hover: Color,
    pub ink: Color,
    pub muted: Color,
    pub line: Color,
    pub accent: Color,
    pub accent_soft: Color,
    pub code: Color,
    pub error: Color,
    pub user_bg: Color,
    pub button_text: Color,
    pub success: Color,
    pub warning: Color,
    pub selection: Color,
    pub motion: f32,
    pub assistant_bg: Color,
    pub logo_bg: Color,
    pub logo_mark: Color,
    pub shadow_color: Color,
    /// 背景极光：前两个是径向光斑，其余并成一道斜向渐变。
    pub grad: [Option<Color>; GRAD_SLOTS],
    pub aurora: f32,
    pub panel_op: f32,
    pub surface_op: f32,
    pub border_op: f32,
    pub message_op: f32,
    pub angle: f32,
}

pub fn hex(s: &str) -> Option<Color> {
    let s = s.trim().trim_start_matches('#');
    let s = if s.len() == 3 { s.chars().flat_map(|c| [c, c]).collect::<String>() } else { s.to_string() };
    if (s.len() != 6 && s.len() != 8) || !s.is_ascii() {
        return None;
    }
    let byte = |i: usize| u8::from_str_radix(&s[i..i + 2], 16).ok();
    let a = if s.len() == 8 { byte(6)? as f32 / 255.0 } else { 1.0 };
    Some(Color::from_rgba8(byte(0)?, byte(2)?, byte(4)?, a))
}

fn pct(a: &Value, key: &str, fallback: f64) -> f32 {
    (a[key].as_f64().unwrap_or(fallback).clamp(0.0, 100.0) / 100.0) as f32
}

/// CSS 的 color-mix(in srgb, c p%, transparent)。
pub fn alpha(c: Color, a: f32) -> Color {
    Color { a: c.a * a, ..c }
}

pub fn css(c: Color) -> String {
    format!("#{:02x}{:02x}{:02x}", (c.r * 255.0).round() as u8, (c.g * 255.0).round() as u8, (c.b * 255.0).round() as u8)
}

impl Pal {
    pub fn line55(&self) -> Color {
        alpha(self.line, self.border_op)
    }

    /// 网页版 body:before 的极光层，按窗口实际尺寸生成 SVG（CSS 径向渐变 farthest-corner 换算）。
    /// 底下垫一层不透明 paper：iced 把 tiny-skia 的预乘像素按直通 alpha 混合，半透明 SVG 会被压暗。
    pub fn aurora_svg(&self, w: f32, h: f32) -> Option<String> {
        let w = w.max(1.0);
        let h = h.max(1.0);
        let [first, second, ..] = self.grad;
        let rest: Vec<Color> = self.grad[2..].iter().flatten().copied().collect();
        if first.is_none() && second.is_none() && rest.is_empty() {
            return None;
        }
        let mut defs = String::new();
        let mut body = String::new();
        // farthest-corner 椭圆：保持 closest-side 的长宽比，放大到经过最远角。
        let radial = |id: &str, c: Color, px: f32, py: f32, stop: f32, defs: &mut String, body: &mut String| {
            let (cx, cy) = (px * w, py * h);
            let (sx, sy) = (px.min(1.0 - px).max(0.001) * w, py.min(1.0 - py).max(0.001) * h);
            let (dx, dy) = (px.max(1.0 - px) * w, py.max(1.0 - py) * h);
            let k = ((dx / sx).powi(2) + (dy / sy).powi(2)).sqrt();
            let (rx, ry) = (sx * k, sy * k);
            let col = css(c);
            defs.push_str(&format!(
                r#"<radialGradient id="{id}" gradientUnits="userSpaceOnUse" cx="{cx}" cy="{cy}" r="{rx}" gradientTransform="translate({cx} {cy}) scale(1 {s}) translate({ncx} {ncy})"><stop offset="0" stop-color="{col}" stop-opacity="{ca}"/><stop offset="{stop}" stop-color="{col}" stop-opacity="0"/></radialGradient>"#,
                s = ry / rx,
                ca = c.a,
                ncx = -cx,
                ncy = -cy,
            ));
            body.push_str(&format!(r#"<rect width="{w}" height="{h}" fill="url(#{id})"/>"#));
        };
        if !rest.is_empty() {
            let a = self.angle.to_radians();
            let (dx, dy) = (a.sin(), -a.cos());
            let len = (w * a.sin()).abs() + (h * a.cos()).abs();
            let (x1, y1) = (w / 2.0 - dx * len / 2.0, h / 2.0 - dy * len / 2.0);
            let (x2, y2) = (w / 2.0 + dx * len / 2.0, h / 2.0 + dy * len / 2.0);
            let mut stops = format!(r#"<stop offset="0.25" stop-color="{}" stop-opacity="0"/>"#, css(rest[0]));
            let n = rest.len();
            for (i, c) in rest.iter().enumerate() {
                let off = if n == 1 { 1.0 } else { 0.25 + 0.75 * i as f32 / (n - 1) as f32 };
                stops.push_str(&format!(r#"<stop offset="{off}" stop-color="{}" stop-opacity="{}"/>"#, css(*c), c.a));
            }
            defs.push_str(&format!(r#"<linearGradient id="l" gradientUnits="userSpaceOnUse" x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}">{stops}</linearGradient>"#));
            body.push_str(&format!(r#"<rect width="{w}" height="{h}" fill="url(#l)"/>"#));
        }
        if let Some(c) = second {
            radial("b", c, 0.92, 0.30, 0.61, &mut defs, &mut body);
        }
        if let Some(c) = first {
            radial("a", c, 0.09, 0.05, 0.54, &mut defs, &mut body);
        }
        Some(format!(
            r#"<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" preserveAspectRatio="none"><defs>{defs}</defs><rect width="{w}" height="{h}" fill="{paper}"/><g opacity="{op}">{body}</g></svg>"#,
            op = self.aurora,
            paper = css(self.paper),
        ))
    }

    pub fn from_appearance(a: &Value) -> Self {
        let c = &a["colors"];
        let base = Self::default();
        let pick = |key: &str, fallback: Color| c[key].as_str().and_then(hex).unwrap_or(fallback);
        let motion = a["motion-speed"].as_f64().unwrap_or(100.0).clamp(50.0, 200.0) as f32 / 100.0;
        Self {
            paper: pick("paper", base.paper),
            sidebar: pick("sidebar", base.sidebar),
            surface: pick("surface", base.surface),
            hover: pick("hover", base.hover),
            ink: pick("ink", base.ink),
            muted: pick("muted", base.muted),
            line: pick("line", base.line),
            accent: pick("accent", base.accent),
            accent_soft: pick("accent-soft", base.accent_soft),
            code: pick("code", base.code),
            error: pick("error", base.error),
            user_bg: pick("user-bg", base.user_bg),
            button_text: pick("button-text", contrast_on(pick("accent", base.accent))),
            success: pick("success", base.success),
            warning: pick("warning", base.warning),
            selection: pick("selection", base.selection),
            motion,
            assistant_bg: pick("assistant-bg", pick("paper", base.paper)),
            logo_bg: pick("logo-bg", pick("accent", base.accent)),
            logo_mark: pick("logo-mark", pick("paper", base.paper)),
            shadow_color: pick("shadow-color", base.shadow_color),
            grad: {
                let mut g = [None; GRAD_SLOTS];
                if let Some(list) = a["gradients"].as_array() {
                    for (slot, v) in g.iter_mut().zip(list.iter()) {
                        *slot = v.as_str().and_then(hex);
                    }
                }
                g
            },
            aurora: pct(a, "aurora-opacity", 42.0),
            panel_op: pct(a, "panel-opacity", 78.0),
            surface_op: pct(a, "surface-opacity", 86.0),
            border_op: pct(a, "border-opacity", 55.0),
            message_op: pct(a, "message-opacity", 66.0),
            angle: a["gradient-angle"].as_f64().unwrap_or(135.0) as f32,
        }
    }

    pub fn theme(&self) -> Theme {
        Theme::custom(
            "OpenMoon",
            iced::theme::Palette {
                background: self.paper,
                text: self.ink,
                primary: self.accent,
                success: self.success,
                warning: self.warning,
                danger: self.error,
            },
        )
    }
}

impl Default for Pal {
    fn default() -> Self {
        let h = |s| hex(s).unwrap();
        Self {
            paper: h("#fbfaf7"),
            sidebar: h("#f0efe9"),
            surface: h("#fffefa"),
            hover: h("#e9e8e1"),
            ink: h("#292c29"),
            muted: h("#6b6f67"),
            line: h("#e3e3da"),
            accent: h("#28574a"),
            accent_soft: h("#e6eee7"),
            code: h("#f1f2eb"),
            error: h("#a44437"),
            user_bg: h("#e6eee7"),
            button_text: h("#ffffff"),
            success: h("#2f7d55"),
            warning: h("#9a6b12"),
            selection: h("#c9dccf"),
            motion: 1.0,
            assistant_bg: h("#fbfaf7"),
            logo_bg: h("#28574a"),
            logo_mark: h("#fbfaf7"),
            shadow_color: h("#030914"),
            grad: [None; GRAD_SLOTS],
            aurora: 0.42,
            panel_op: 0.78,
            surface_op: 0.86,
            border_op: 0.55,
            message_op: 0.66,
            angle: 135.0,
        }
    }
}

fn luminance(c: Color) -> f32 {
    let f = |v: f32| if v <= 0.03928 { v / 12.92 } else { ((v + 0.055) / 1.055).powf(2.4) };
    0.2126 * f(c.r) + 0.7152 * f(c.g) + 0.0722 * f(c.b)
}

pub fn contrast_on(bg: Color) -> Color {
    if luminance(bg) > 0.4 { Color::from_rgb8(0x1a, 0x1d, 0x1a) } else { Color::WHITE }
}
