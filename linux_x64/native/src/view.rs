//! 视图层：按网页工作台（workbench.css + aurora.css）在 Chromium 里实测出来的尺寸、字号、行高、配色 1:1 还原。
//! 数字都来自 1440×900 下的计算样式；断点跟网页版的 @media 一致（1600 / 1200 / 1030 / 760）。
use super::*;
use crate::style::alpha;
use iced::border::Radius;
use iced::widget::text::LineHeight;
use iced::widget::{Space, Text, column, rich_text, row, stack};
use iced::{Background, Border, ContentFit, Shadow, Vector};
use std::sync::OnceLock;

pub mod modal;
mod palette;
use modal::{Kind, Msg as ModalMsg, Pane};

type El<'a> = Element<'a, Message>;

// ---------- 断点 ----------

pub struct Metrics {
    pub rail: f32,
    side_x: f32,
    side_top: f32,
    pub inspector: f32,
    pub overlay_inspector: bool,
    pub mobile: bool,
    msg_max: f32,
    msg_pad: Padding,
    wrap_x: f32,
    wrap_bottom: f32,
    top_h: f32,
    top_x: f32,
    top_gap: f32,
}

pub fn metrics(w: f32) -> Metrics {
    let mobile = w <= 760.0;
    let narrow = w <= 1200.0;
    let wide = w >= 1600.0;
    Metrics {
        rail: if mobile { 260.0 } else if narrow { 220.0 } else { 248.0 },
        side_x: if narrow { 12.0 } else { 17.0 },
        side_top: if wide { 32.0 } else { 29.0 },
        inspector: if mobile {
            w.min(370.0)
        } else if w <= 1030.0 {
            340.0
        } else if narrow {
            300.0
        } else if wide {
            375.0
        } else {
            338.0
        },
        overlay_inspector: w <= 1030.0,
        mobile,
        msg_max: if wide { 880.0 } else if w <= 1030.0 { 760.0 } else { 810.0 },
        msg_pad: if mobile {
            pad(27.0, 22.0, 28.0, 22.0)
        } else if narrow {
            pad(28.0, 29.0, 28.0, 29.0)
        } else if wide {
            pad(48.0, 42.0, 45.0, 42.0)
        } else {
            pad(36.0, 42.0, 45.0, 42.0)
        },
        wrap_x: if mobile { 15.0 } else if narrow { 29.0 } else { 42.0 },
        wrap_bottom: if mobile { 12.0 } else if narrow { 15.0 } else { 17.0 },
        top_h: if mobile { 66.0 } else if wide { 85.0 } else { 79.0 },
        top_x: if mobile { 13.0 } else if narrow { 20.0 } else { 28.0 },
        top_gap: if mobile { 9.0 } else { 15.0 },
    }
}

fn pad(top: f32, right: f32, bottom: f32, left: f32) -> Padding {
    Padding { top, right, bottom, left }
}

// ---------- 图标：直接取网页版 index.html 里的 SVG sprite ----------

fn sprite_map() -> &'static HashMap<String, String> {
    static MAP: OnceLock<HashMap<String, String>> = OnceLock::new();
    MAP.get_or_init(|| {
        let html = include_str!("../../src/openmoon/web/index.html");
        let mut map = HashMap::new();
        let mut rest = html;
        while let Some(i) = rest.find("<symbol id=\"i-") {
            rest = &rest[i + 14..];
            let Some(q) = rest.find('"') else { break };
            let name = rest[..q].to_string();
            let Some(open) = rest.find('>') else { break };
            let Some(close) = rest.find("</symbol>") else { break };
            map.insert(name, rest[open + 1..close].to_string());
            rest = &rest[close..];
        }
        // 网页版输入栏里内联的几个图标。
        map.insert("chev-down".into(), r#"<path d="m6 9 6 6 6-6"/>"#.into());
        map.insert("chev-up".into(), r#"<path d="m6 15 6-6 6 6"/>"#.into());
        map.insert("chev-open".into(), r#"<path d="m5 9 7 7 7-7"/>"#.into());
        map.insert("shield".into(), r#"<path d="M12 3 4 6v6q0 5 8 10 8-5 8-10V6Z M9 12l2 2 4-5"/>"#.into());
        map
    })
}

pub fn sprite(name: &str, stroke: f32) -> svg::Handle {
    let inner = sprite_map().get(name).map(String::as_str).unwrap_or("");
    svg::Handle::from_memory(
        format!(
            r##"<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="#000" stroke-width="{stroke}" stroke-linecap="round" stroke-linejoin="round">{inner}</svg>"##
        )
        .into_bytes(),
    )
}

/// 网页版 `svg{width:19px;height:19px}`，多数地方只改了宽：盒子仍是 19px 高，会撑高所在的行。
fn ico<'a>(name: &str, color: Color, size: f32) -> El<'a> {
    svg(sprite(name, 1.6)).width(size).height(size.max(19.0)).style(move |_, _| svg::Style { color: Some(color) }).into()
}

/// 宽高都显式设置过的图标（12×12、15×15 这类）。
fn ico_w<'a>(name: &str, color: Color, size: f32, stroke: f32) -> El<'a> {
    svg(sprite(name, stroke)).width(size).height(size).style(move |_, _| svg::Style { color: Some(color) }).into()
}

fn ico_sq<'a>(name: &str, color: Color, size: f32) -> El<'a> {
    ico_w(name, color, size, 1.6)
}

/// 空状态那块斜放的方框：单独一层，按 --line 着色（单色着色走的是正确的 alpha 路径）。
pub fn orbit_svg(_p: &Pal) -> svg::Handle {
    svg::Handle::from_memory(
        r##"<svg xmlns="http://www.w3.org/2000/svg" viewBox="-4 -4 61 61"><g transform="rotate(-7 26.5 26.5)"><rect x="0.5" y="0.5" width="52" height="52" rx="16.5" fill="none" stroke="#000"/></g></svg>"##
            .as_bytes()
            .to_vec(),
    )
}

fn orbit<'a>(p: Pal, orbit: &svg::Handle) -> El<'a> {
    let frame = svg(orbit.clone()).width(61).height(61).style(move |_, _| svg::Style { color: Some(p.line) });
    stack![frame, container(ico_w("moon", p.accent, 28.0, 1.2)).center(61)].into()
}

// ---------- 文本与样式小工具 ----------

fn t<'a>(s: impl text::IntoFragment<'a>, size: f32, lh: f32) -> Text<'a> {
    text(s).size(size).line_height(LineHeight::Absolute(lh.into()))
}

/// letter-spacing：iced 没有字距，单行短标签逐字排开。
fn spaced<'a>(s: &str, size: f32, lh: f32, ls: f32, font: Font, color: Color) -> El<'a> {
    iced::widget::Row::with_children(s.chars().map(|c| t(c.to_string(), size, lh).font(font).color(color).into()))
        .spacing(ls)
        .into()
}

fn gap<'a>(h: f32) -> El<'a> {
    Space::new().height(h).into()
}

fn hgap<'a>(w: f32) -> El<'a> {
    Space::new().width(w).into()
}

fn hline<'a>(c: Color) -> El<'a> {
    container(Space::new()).width(Fill).height(1).style(move |_| container::Style::default().background(c)).into()
}

fn vline<'a>(c: Color) -> El<'a> {
    container(Space::new()).width(1).height(Fill).style(move |_| container::Style::default().background(c)).into()
}

fn bg(c: Color) -> impl Fn(&Theme) -> container::Style {
    move |_| container::Style { background: Some(c.into()), ..Default::default() }
}

fn boxed(bgc: Option<Color>, line: Option<Color>, radius: impl Into<Radius>) -> impl Fn(&Theme) -> container::Style {
    let radius = radius.into();
    move |_| container::Style {
        background: bgc.map(Background::from),
        border: Border { color: line.unwrap_or(Color::TRANSPARENT), width: if line.is_some() { 1.0 } else { 0.0 }, radius },
        ..Default::default()
    }
}

fn brighten(c: Color, k: f32) -> Color {
    Color { r: (c.r * k).min(1.0), g: (c.g * k).min(1.0), b: (c.b * k).min(1.0), a: c.a }
}

/// 网页版所有 button 的默认行为：透明底，悬停换 --hover，禁用 .38 透明度。
fn bstyle(
    p: Pal,
    fill: Option<Color>,
    hover: Option<Color>,
    fg: Color,
    hover_fg: Color,
    line: Option<Color>,
    radius: impl Into<Radius>,
) -> impl Fn(&Theme, button::Status) -> button::Style {
    let radius = radius.into();
    move |_, status| {
        let (b, f, k) = match status {
            button::Status::Hovered | button::Status::Pressed => (hover.or(fill), hover_fg, 1.0),
            button::Status::Disabled => (fill, fg, 0.38),
            button::Status::Active => (fill, fg, 1.0),
        };
        let _ = p;
        button::Style {
            background: b.map(|c| Background::from(alpha(c, k))),
            text_color: alpha(f, k),
            border: Border { color: line.map(|c| alpha(c, k)).unwrap_or(Color::TRANSPARENT), width: if line.is_some() { 1.0 } else { 0.0 }, radius },
            ..Default::default()
        }
    }
}

fn ghost(p: Pal, fg: Color, radius: f32) -> impl Fn(&Theme, button::Status) -> button::Style {
    bstyle(p, None, Some(p.hover), fg, fg, None, radius)
}

fn icon_button<'a>(p: Pal, name: &str, icon_size: f32, size: f32, msg: Option<Message>) -> El<'a> {
    button(container(ico(name, p.muted, icon_size)).center(size))
        .padding(0)
        .width(size)
        .height(size)
        .style(ghost(p, p.muted, 6.0))
        .on_press_maybe(msg)
        .into()
}

fn text_icon_button<'a>(p: Pal, glyph: &'a str, size: f32, msg: Option<Message>) -> El<'a> {
    button(container(t(glyph, 10.0, 15.0).font(MONO)).center(size))
        .padding(0)
        .width(size)
        .height(size)
        .style(ghost(p, p.muted, 6.0))
        .on_press_maybe(msg)
        .into()
}

fn dot<'a>(c: Color) -> El<'a> {
    container(Space::new()).width(5).height(5).style(boxed(Some(c), None, 2.5)).into()
}

fn menu_style(p: Pal) -> impl Fn(&Theme) -> container::Style {
    move |_| container::Style {
        background: Some(p.surface.into()),
        text_color: Some(p.ink),
        border: border::rounded(12),
        shadow: Shadow { color: Color::from_rgba8(0x10, 0x1b, 0x30, 0.19), offset: Vector::new(0.0, 6.0), blur_radius: 26.0 },
        ..Default::default()
    }
}

fn menu_item<'a>(p: Pal, label: &'a str, checked: bool, color: Option<Color>, msg: Message) -> El<'a> {
    let fg = color.unwrap_or(if checked { p.accent } else { p.ink });
    let mut r = row![t(label, 13.0, 20.8).font(if checked { BOLD } else { UI }).color(fg), space::horizontal()].height(Fill).align_y(Alignment::Center);
    if checked {
        r = r.push(ico_w("check", p.accent, 13.0, 2.0));
    }
    button(r).padding([0, 11]).height(35).width(Fill).style(ghost(p, fg, 8.0)).on_press(msg).into()
}

/// 本地时区偏移（秒），启动时问一次 `date +%z`。
fn tz_offset() -> i64 {
    static OFF: OnceLock<i64> = OnceLock::new();
    *OFF.get_or_init(|| {
        let out = std::process::Command::new("date").arg("+%z").output().ok();
        let s = out.map(|o| String::from_utf8_lossy(&o.stdout).trim().to_string()).unwrap_or_default();
        if s.len() == 5 {
            let sign = if s.starts_with('-') { -1 } else { 1 };
            let h: i64 = s[1..3].parse().unwrap_or(0);
            let m: i64 = s[3..5].parse().unwrap_or(0);
            sign * (h * 3600 + m * 60)
        } else {
            0
        }
    })
}

pub fn time_label(ts: f64) -> String {
    if ts <= 0.0 {
        return String::new();
    }
    let s = (ts as i64 + tz_offset()).rem_euclid(86400);
    format!("{:02}:{:02}", s / 3600, s % 3600 / 60)
}

/// zh-CN 的 month/day 两位数：12/14
fn date_label(ts: f64) -> String {
    let days = (ts as i64 + tz_offset()).div_euclid(86400);
    // civil_from_days（Howard Hinnant）
    let z = days + 719468;
    let era = z.div_euclid(146097);
    let doe = z - era * 146097;
    let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = doy - (153 * mp + 2) / 5 + 1;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    if crate::i18n::language() == "ru" { format!("{d:02}.{m:02}") } else { format!("{m:02}/{d:02}") }
}

pub fn short_path(p: &str) -> String {
    let home = api::home();
    let home = home.to_string_lossy();
    match p.strip_prefix(home.as_ref()) {
        Some(rest) if rest.is_empty() || rest.starts_with('/') => format!("~{rest}"),
        _ => p.to_string(),
    }
}

fn hidden_notice(item: &Item) -> bool {
    let s = item.text.trim_start();
    s.starts_with("已精简") && (s.contains("条历史工具输出") || s.contains("条工具历史输出"))
}

pub fn chat_visible(item: &Item) -> bool {
    match item.kind.as_str() {
        "user" | "assistant" => true,
        "notice" => !hidden_notice(item),
        _ => false,
    }
}

// ---------- Markdown ----------

pub struct MdViewer {
    pub pal: Pal,
}

impl<'a> markdown::Viewer<'a, Message> for MdViewer {
    fn on_link_click(url: markdown::Uri) -> Message {
        Message::Link(url.to_string())
    }

    fn paragraph(&self, settings: markdown::Settings, text: &markdown::Text) -> El<'a> {
        rich_text(text.spans(settings.style))
            .size(settings.text_size)
            .line_height(LineHeight::Absolute(27.3.into()))
            .on_link_click(Message::Link)
            .into()
    }

    fn heading(
        &self,
        settings: markdown::Settings,
        level: &'a markdown::HeadingLevel,
        text: &'a markdown::Text,
        index: usize,
    ) -> El<'a> {
        let size = match level {
            markdown::HeadingLevel::H1 => 22.0,
            markdown::HeadingLevel::H2 => 19.0,
            markdown::HeadingLevel::H3 => 16.0,
            _ => 14.0,
        };
        let body = rich_text(text.spans(settings.style))
            .size(size)
            .font(BOLD)
            .line_height(LineHeight::Relative(1.5))
            .on_link_click(Message::Link);
        container(body).padding(Padding { top: if index == 0 { 0.0 } else { 8.0 }, ..Padding::ZERO }).into()
    }

    fn code_block(
        &self,
        _settings: markdown::Settings,
        language: Option<&'a str>,
        code: &'a str,
        lines: &'a [markdown::Text],
    ) -> El<'a> {
        let p = self.pal;
        let style = md_style(p);
        let head = container(
            row![
                t(language.unwrap_or(""), 10.0, 16.0).font(MONO).color(p.muted),
                space::horizontal(),
                button(t(crate::i18n::tr("复制"), 10.0, 15.0))
                    .padding([4, 7])
                    .style(ghost(p, p.muted, 3.0))
                    .on_press(Message::Copy(code.to_string())),
            ]
            .align_y(Alignment::Center),
        )
        .padding([5, 12]);
        // 网页版代码块不做语法高亮：按原文逐行排，空格宽度跟等宽字体走（markdown 的 span 会把空白交给回退字体）。
        let _ = (lines, style);
        let body = scrollable(
            container(Column::with_children(code.trim_end_matches('\n').split('\n').map(|line| {
                t(line.replace('\t', "    "), 12.0, 22.4)
                    .font(MONO)
                    .color(p.ink)
                    .wrapping(text::Wrapping::None)
                    .into()
            })))
            .padding([16, 19]),
        )
        .direction(scrollable::Direction::Horizontal(scrollable::Scrollbar::new().width(5).scroller_width(5)));
        container(
            container(column![head, hline(p.line), body])
                .width(Fill)
                .padding(1)
                .clip(true)
                .style(boxed(Some(p.code), Some(p.line55()), 7.0)),
        )
        .padding([5, 0])
        .into()
    }
}

pub fn md_style(p: Pal) -> markdown::Style {
    let mut style = markdown::Style::from_palette(p.theme().palette());
    style.inline_code_highlight.background = p.code.into();
    style.inline_code_highlight.border = border::rounded(4);
    style.inline_code_padding = Padding { top: 1.0, right: 5.0, bottom: 1.0, left: 5.0 };
    style.inline_code_color = p.ink;
    style.inline_code_font = MONO;
    style.code_block_font = MONO;
    style.link_color = p.accent;
    style
}

pub fn md_settings(p: Pal) -> markdown::Settings {
    let mut s = markdown::Settings::with_text_size(14, md_style(p));
    s.h1_size = 22.into();
    s.h2_size = 19.into();
    s.h3_size = 16.into();
    s.h4_size = 14.into();
    s.code_size = 12.into();
    s.spacing = 14.into();
    s
}

// ---------- 整体 ----------

impl App {
    pub fn view(&self) -> El<'_> {
        let p = self.pal;
        let m = metrics(self.win.width);
        let content: El<'_> = match &self.fatal {
            Some(err) => self.fatal_view(err),
            None => self.workspace_view(&m),
        };
        let ground: El<'_> = match &self.aurora {
            Some(h) => svg(h.clone()).width(Fill).height(Fill).content_fit(ContentFit::Fill).into(),
            None => container(Space::new()).width(Fill).height(Fill).style(bg(p.paper)).into(),
        };
        let mut layers = stack![ground];
        layers = layers.push(content);
        if let Some(dialog) = self.modal_view() {
            layers = layers.push(dialog);
        }
        if let Some(dialog) = self.permission_view() {
            layers = layers.push(dialog);
        }
        if let Some((_, msg)) = &self.toast {
            layers = layers.push(
                container(
                    container(t(msg.as_str(), 12.0, 19.2).color(p.ink))
                        .padding([9, 15])
                        .style(move |_| container::Style {
                            background: Some(p.surface.into()),
                            border: Border { color: p.line, width: 1.0, radius: 8.0.into() },
                            shadow: Shadow { color: alpha(p.shadow_color, 0.35), offset: Vector::new(0.0, 8.0), blur_radius: 30.0 },
                            ..Default::default()
                        }),
                )
                .width(Fill)
                .height(Fill)
                .align_x(Alignment::Center)
                .align_y(iced::Bottom)
                .padding(Padding { bottom: 28.0, ..Padding::ZERO }),
            );
        }
        widgets::zoom_guard(layers, Message::Zoom).into()
    }

    fn fatal_view<'a>(&'a self, err: &'a str) -> El<'a> {
        let p = self.pal;
        center(
            column![
                orbit(p, &self.orbit),
                gap(16.0),
                t(crate::i18n::tr("连不上OpenMoon服务"), 23.0, 33.0).font(MEDIUM).color(p.ink),
                gap(10.0),
                t(err, 12.0, 19.2).color(p.muted),
                gap(20.0),
                button(t(crate::i18n::tr("重试"), 12.0, 19.2))
                    .padding([9, 18])
                    .style(bstyle(p, Some(p.accent), Some(brighten(p.accent, 1.15)), p.button_text, p.button_text, None, 6.0))
                    .on_press(Message::Retry),
            ]
            .align_x(Alignment::Center)
            .max_width(520),
        )
        .into()
    }

    fn workspace_view(&self, m: &Metrics) -> El<'_> {
        let p = self.pal;
        let main = self.main_view(m);
        if m.mobile {
            let open = self.mobile_nav.interpolate(0.0, 1.0, self.now);
            let mut s = stack![main].width(Fill).height(Fill);
            if open > 0.001 {
                s = s.push(
                    iced::widget::mouse_area(
                        container(Space::new())
                            .width(Fill)
                            .height(Fill)
                            .style(bg(Color { a: 0.44 * open, ..Color::from_rgb8(0x14, 0x25, 0x1c) })),
                    )
                    .on_press(Message::ToggleSidebar),
                );
                s = s.push(
                    container(widgets::slide(self.sidebar_view(m), m.rail, m.rail * open))
                        .height(Fill)
                        .style(move |_| container::Style {
                            shadow: Shadow { color: alpha(p.shadow_color, 0.13), offset: Vector::new(0.0, 20.0), blur_radius: 90.0 },
                            ..Default::default()
                        }),
                );
            }
            return s.into();
        }
        let visible = self.sidebar.interpolate(0.0, m.rail, self.now);
        row![widgets::slide(self.sidebar_view(m), m.rail, visible), main].height(Fill).into()
    }

    // ---------- 左侧栏 ----------

    fn sidebar_view(&self, m: &Metrics) -> El<'_> {
        let p = self.pal;
        let line = p.line55();
        let brand = row![
            container(ico_w("moon", p.logo_mark, 24.0, 1.4)).center(37).style(boxed(Some(p.logo_bg), None, 11.0)),
            column![
                spaced("OpenMoon", 19.0, 30.4, 1.0, BOLD, p.ink),
                gap(1.0),
                spaced("WORKSPACE", 9.0, 11.7, 2.0, MEDIUM, p.muted),
            ],
        ]
        .spacing(12)
        .align_y(Alignment::Center);
        let new_chat = button(
            row![
                ico("plus", p.accent, 17.0),
                t(crate::i18n::tr("新对话"), 14.0, 22.4).font(MEDIUM),
                space::horizontal(),
                t("⌘ N", 10.0, 16.0).color(p.muted)
            ]
            .spacing(11)
            .height(Fill)
            .align_y(Alignment::Center),
        )
        .padding([0, 12])
        .height(43)
        .width(Fill)
        .style({
            let base = bstyle(p, Some(alpha(p.surface, p.surface_op)), Some(p.hover), p.ink, p.ink, Some(line), 7.0);
            move |th: &Theme, st| button::Style {
                shadow: Shadow { color: Color::from_rgba8(17, 17, 17, 0.02), offset: Vector::new(0.0, 1.0), blur_radius: 3.0 },
                ..base(th, st)
            }
        })
        .on_press(Message::NewChat);
        let search = button(
            row![
                ico("search", p.muted, 16.0),
                t(crate::i18n::tr("搜索与命令"), 12.0, 19.2),
                space::horizontal(),
                t("⌘ K", 10.0, 16.0).color(p.muted)
            ]
            .spacing(11)
            .align_y(Alignment::Center),
        )
        .padding([13, 12])
        .width(Fill)
        .style(ghost(p, p.muted, 6.0))
        .on_press(Message::Modal(ModalMsg::Commands));
        let label = container(
            row![
                t(crate::i18n::tr("会话"), 11.0, 17.6).color(p.muted),
                space::horizontal(),
                icon_button(p, "activity", 16.0, 27.0, Some(Message::RefreshSessions))
            ]
            .align_y(Alignment::Center),
        )
        .padding(pad(23.0, 10.0, 8.0, 10.0));
        let query = container(column![
            text_input(crate::i18n::tr("查找会话…"), &self.session_query)
                .id(Id::new(SESSION_SEARCH))
                .on_input(Message::SessionQuery)
                .size(12)
                .line_height(LineHeight::Absolute(19.2.into()))
                .padding([5, 1])
                .font(UI)
                .style(plain_input(p)),
            hline(p.line),
        ])
        .padding(pad(0.0, 9.0, 10.0, 9.0));

        let needle = self.session_query.trim().to_lowercase();
        let rows: Vec<El<'_>> = self
            .sessions
            .iter()
            .filter(|s| needle.is_empty() || s.title.to_lowercase().contains(&needle))
            .map(|s| self.session_row(s))
            .collect();
        let list: El<'_> = if rows.is_empty() {
            container(t(if self.sessions.is_empty() { crate::i18n::tr("还没有保存的会话") } else { crate::i18n::tr("没有匹配的会话") }, 11.0, 17.6).color(p.muted))
                .padding([8, 13])
                .height(Fill)
                .into()
        } else {
            scrollable(Column::with_children(rows).spacing(3))
                .direction(scrollable::Direction::Vertical(scrollable::Scrollbar::new().width(3).scroller_width(3)))
                .style(thin_scroll(p))
                .height(Fill)
                .into()
        };
        let lib = |name: &'static str, label: &'static str, arrow: bool, msg: Message| -> El<'_> {
            let mut r = row![ico(name, p.muted, 16.0), t(label, 12.0, 19.2)].spacing(12).align_y(Alignment::Center);
            if arrow {
                r = r.push(space::horizontal()).push(t("↗", 11.0, 17.6).color(p.muted));
            }
            button(r).padding([9, 12]).width(Fill).style(ghost(p, p.ink, 6.0)).on_press(msg).into()
        };
        let library = column![
            gap(12.0),
            hline(line),
            gap(16.0),
            lib("tool", crate::i18n::tr("工具"), true, Message::Modal(ModalMsg::Catalog(Kind::Tools))),
            lib("book", crate::i18n::tr("技能"), false, Message::Modal(ModalMsg::Catalog(Kind::Skills))),
            lib("memory", crate::i18n::tr("记忆"), false, Message::Modal(ModalMsg::Catalog(Kind::Memory))),
            gap(16.0),
        ];
        let bottom = column![
            hline(line),
            container(
                row![
                    button(row![ico("sliders", p.muted, 17.0), t(crate::i18n::tr("设置"), 12.0, 19.2)].spacing(12).align_y(Alignment::Center))
                        .padding([7, 10])
                        .style(ghost(p, p.ink, 5.0))
                        .on_press(Message::Modal(ModalMsg::Settings(Pane::Connection))),
                    space::horizontal(),
                    icon_button(p, "sun", 17.0, 34.0, Some(Message::Modal(ModalMsg::Settings(Pane::Appearance)))),
                ]
                .align_y(Alignment::Center),
            )
            .padding(pad(12.0, 3.0, 17.0, 3.0)),
        ];
        let body = column![
            container(brand).padding(pad(0.0, 9.0, 30.0, 9.0)),
            new_chat,
            gap(4.0),
            search,
            label,
            query,
            list,
            library,
            bottom,
        ];
        container(row![
            container(body).width(Fill).height(Fill).padding(pad(m.side_top, m.side_x, 0.0, m.side_x)),
            vline(line),
        ])
        .width(m.rail)
        .height(Fill)
        .style(bg(alpha(p.sidebar, p.panel_op)))
        .into()
    }

    fn session_row<'a>(&'a self, s: &'a Session) -> El<'a> {
        let p = self.pal;
        if let Some((path, draft)) = &self.renaming {
            if path == &s.path {
                return container(
                    text_input(crate::i18n::tr("会话标题"), draft)
                        .id(Id::new(RENAME))
                        .on_input(Message::RenameDraft)
                        .on_submit(Message::CommitRename)
                        .size(12)
                        .line_height(LineHeight::Absolute(19.2.into()))
                        .padding([9, 12])
                        .style(field_input(p)),
                )
                .padding([0, 0])
                .into();
            }
        }
        if self.deleting.as_deref() == Some(s.path.as_str()) {
            return container(
                column![
                    t(localized!("删除「{}」？", "Delete “{}”?", "「{}」を削除しますか？", "Удалить «{}»?", clip(&s.title, 18)), 12.0, 19.2).color(p.ink),
                    gap(8.0),
                    row![
                        space::horizontal(),
                        button(t(crate::i18n::tr("取消"), 11.0, 17.6)).padding([4, 10]).style(ghost(p, p.muted, 5.0)).on_press(Message::Dismiss),
                        button(t(crate::i18n::tr("删除"), 11.0, 17.6))
                            .padding([4, 10])
                            .style(bstyle(p, Some(p.error), Some(brighten(p.error, 1.1)), p.paper, p.paper, None, 5.0))
                            .on_press(Message::Delete(s.path.clone())),
                    ]
                    .spacing(6),
                ],
            )
            .padding(pad(10.0, 10.0, 10.0, 13.0))
            .width(Fill)
            .style(boxed(Some(p.hover), None, 6.0))
            .into();
        }
        let active = self.snap.session_path.as_deref() == Some(s.path.as_str()) || (self.snap.demo && s.path == "demo");
        let label = column![
            t(clip(&s.title, 24), 12.0, 19.2).color(p.ink).wrapping(text::Wrapping::None),
            gap(4.0),
            t(localized!("{} · {} 轮对话", "{} · Turns: {}", "{} · {} 往復", "{} · Обменов: {}", date_label(s.saved_at), s.turns), 10.0, 16.0).color(p.muted),
        ];
        let base = button(label)
            .width(Fill)
            .padding(pad(10.0, 10.0, 10.0, 13.0))
            .style(bstyle(p, active.then_some(p.hover), Some(p.hover), p.ink, p.ink, None, 6.0))
            .on_press(Message::Load(s.path.clone()));
        let menu_open = self.session_menu.as_deref() == Some(s.path.as_str());
        let menu = menu_open.then(|| -> El<'a> {
            container(column![
                menu_item(p, crate::i18n::tr("重命名"), false, None, Message::StartRename(s.path.clone(), s.title.clone())),
                menu_item(p, crate::i18n::tr("删除"), false, Some(p.error), Message::AskDelete(s.path.clone())),
            ])
            .padding(5)
            .width(156)
            .style(menu_style(p))
            .into()
        });
        let more = widgets::popup(
            button(container(ico("more", p.muted, 16.0)).center(27))
                .padding(0)
                .width(27)
                .height(27)
                .style(ghost(p, p.muted, 6.0))
                .on_press(Message::SessionMenu(if menu_open { None } else { Some(s.path.clone()) })),
            menu,
            false,
            true,
            4.0,
            Message::SessionMenu(None),
        );
        let top = container(more).width(Fill).height(Fill).align_x(iced::Right).align_y(Alignment::Center).padding(pad(0.0, 4.0, 0.0, 0.0));
        if menu_open { stack![base, top].into() } else { hover(base, top) }
    }

    // ---------- 主区域 ----------

    fn main_view(&self, m: &Metrics) -> El<'_> {
        let open = self.inspector.interpolate(0.0, m.inspector, self.now);
        let chat = self.chat_view(m);
        let body: El<'_> = if m.overlay_inspector {
            let mut s = stack![chat].width(Fill).height(Fill);
            if open > 0.5 {
                let p = self.pal;
                s = s.push(
                    container(
                        container(widgets::slide_right(self.inspector_view(m), m.inspector, open)).height(Fill).style(move |_| {
                            container::Style {
                                shadow: Shadow {
                                    color: Color::from_rgba8(0x17, 0x21, 0x1b, 0.08),
                                    offset: Vector::new(-10.0, 0.0),
                                    blur_radius: 40.0,
                                },
                                background: Some(p.paper.into()),
                                ..Default::default()
                            }
                        }),
                    )
                    .width(Fill)
                    .height(Fill)
                    .align_x(iced::Right),
                );
            }
            s.into()
        } else {
            row![chat, widgets::slide_right(self.inspector_view(m), m.inspector, open)].height(Fill).into()
        };
        column![self.topbar(m), body].width(Fill).height(Fill).into()
    }

    fn topbar(&self, m: &Metrics) -> El<'_> {
        let p = self.pal;
        let title = if self.snap.title.is_empty() { crate::i18n::tr("新对话").to_string() } else { clip(crate::i18n::title(&self.snap.title), 60) };
        let sub = if self.snap.demo {
            crate::i18n::tr("本地工作台 · 离线预览")
        } else if self.snap.busy {
            crate::i18n::tr("正在运行")
        } else {
            crate::i18n::tr("本地工作台")
        };
        let mut actions = row![].spacing(if m.mobile { 1 } else { 5 }).align_y(Alignment::Center);
        if self.snap.demo {
            actions = actions.push(
                container(container(t(crate::i18n::tr("离线预览"), 9.0, 14.4).color(p.muted)).padding([4, 8]).style(boxed(None, Some(p.line), 4.0)))
                    .padding(pad(0.0, 7.0, 0.0, 0.0)),
            );
        }
        let expanded = self.inspector.value();
        let (ifg, ibg) = if expanded { (p.accent, Some(p.accent_soft)) } else { (p.muted, None) };
        let mut toggle_row = row![ico("terminal", ifg, 16.0)].spacing(8).align_y(Alignment::Center);
        if !m.mobile {
            toggle_row = toggle_row.push(t(crate::i18n::tr("工作区"), 12.0, 19.2));
        }
        actions = actions
            .push(icon_button(p, "search", 19.0, 34.0, Some(Message::Find)))
            .push(icon_button(p, "download", 19.0, 34.0, Some(Message::Export)))
            .push(container(container(Space::new()).width(1).height(19).style(bg(p.line))).padding([0, 9]))
            .push(
                button(toggle_row)
                    .padding(if m.mobile { [7, 7] } else { [7, 10] })
                    .style(bstyle(p, ibg, Some(if expanded { p.accent_soft } else { p.hover }), ifg, if expanded { p.accent } else { p.ink }, None, 5.0))
                    .on_press(Message::ToggleInspector),
            );
        let bar = row![
            icon_button(p, "panel", 19.0, 34.0, Some(Message::ToggleSidebar)),
            column![
                t(title, 13.0, 20.8).font(BOLD).color(p.ink).wrapping(text::Wrapping::None),
                gap(2.0),
                spaced(sub, 10.0, 16.0, 0.4, UI, p.muted),
            ],
            space::horizontal(),
            actions,
        ]
        .spacing(m.top_gap)
        .align_y(Alignment::Center);
        container(column![
            container(bar).padding([0.0, m.top_x]).height(m.top_h - 1.0).width(Fill).center_y(m.top_h - 1.0).clip(true),
            hline(p.line55()),
        ])
        .width(Fill)
        .style(bg(alpha(p.paper, 0.4)))
        .into()
    }

    fn chat_view(&self, m: &Metrics) -> El<'_> {
        let p = self.pal;
        let mut col = Column::new().width(Fill).height(Fill);
        if let Some(q) = &self.find {
            let hits = self.find_hits();
            col = col.push(
                container(
                    row![
                        ico("search", p.muted, 15.0),
                        text_input(crate::i18n::tr("查找当前对话…"), q)
                            .id(Id::new(FIND))
                            .on_input(Message::FindQuery)
                            .size(11)
                            .line_height(LineHeight::Absolute(17.6.into()))
                            .padding(0)
                            .style(plain_input(p)),
                        t(if q.trim().is_empty() { String::new() } else { localized!("{hits} 条", "Matches: {hits}", "{hits} 件", "Найдено: {hits}") }, 10.0, 16.0).color(p.muted),
                        icon_button(p, "close", 16.0, 27.0, Some(Message::Find)),
                    ]
                    .spacing(10)
                    .align_y(Alignment::Center),
                )
                .padding([8, 20]),
            );
            col = col.push(hline(p.line));
        }
        let mut transcript = stack![self.transcript(m)].width(Fill).height(Fill);
        if !self.stick {
            transcript = transcript.push(
                container(
                    button(t(crate::i18n::tr("↓ 回到最新"), 10.0, 16.0).color(p.ink))
                        .padding([6, 14])
                        .style({
                            let base = bstyle(p, Some(alpha(p.surface, p.surface_op)), Some(p.hover), p.ink, p.ink, Some(p.line55()), 20.0);
                            move |th: &Theme, st| button::Style {
                                shadow: Shadow { color: Color::from_rgba8(17, 17, 17, 0.07), offset: Vector::new(0.0, 2.0), blur_radius: 10.0 },
                                ..base(th, st)
                            }
                        })
                        .on_press(Message::Bottom),
                )
                .width(Fill)
                .height(Fill)
                .align_x(Alignment::Center)
                .align_y(iced::Bottom)
                .padding(pad(0.0, 0.0, 3.0, 0.0)),
            );
        }
        col.push(transcript).push(self.composer_view(m)).into()
    }

    fn find_hits(&self) -> usize {
        let Some(q) = self.find.as_ref().map(|q| q.trim().to_lowercase()).filter(|q| !q.is_empty()) else { return 0 };
        self.snap.items.iter().filter(|i| chat_visible(i) && i.text.to_lowercase().contains(&q)).count()
    }

    fn transcript(&self, m: &Metrics) -> El<'_> {
        let p = self.pal;
        let visible: Vec<&Item> = self.snap.items.iter().filter(|i| chat_visible(i)).collect();
        if visible.is_empty() && self.online && self.snap.error.as_deref().is_none_or(|e| e.trim().is_empty()) {
            return container(
                column![
                    orbit(p, &self.orbit),
                    gap(16.0),
                    t(crate::i18n::tr("从这里开始。"), if m.mobile { 23.0 } else { 26.0 }, 37.6).font(MEDIUM).color(p.ink),
                    gap(10.0),
                    t(short_path(&self.snap.workspace), if m.mobile { 10.0 } else { 11.0 }, 14.5).font(MONO).color(p.muted),
                ]
                .align_x(Alignment::Center),
            )
            .center(Fill)
            .padding(35)
            .into();
        }
        let start = visible.len().saturating_sub(self.shown);
        let mut col = Column::new().padding(m.msg_pad).width(Fill).max_width(m.msg_max);
        if start > 0 {
            col = col.push(
                container(
                    button(t(localized!("显示更早的 {} 条", "Show earlier messages ({})", "前の {} 件を表示", "Показать предыдущие сообщения ({})", start.min(PAGE)), 11.0, 17.6))
                        .padding([6, 14])
                        .style(bstyle(p, None, Some(p.hover), p.muted, p.ink, Some(p.line55()), 20.0))
                        .on_press(Message::More),
                )
                .center_x(Fill),
            );
            col = col.push(gap(22.0));
        }
        if let Some(err) = self.snap.error.as_ref().filter(|e| !e.trim().is_empty()) {
            col = col.push(notice(p, &localized!("初始化失败：{err}", "Couldn’t start: {err}", "初期化に失敗しました：{err}", "Ошибка запуска: {err}"), true)).push(gap(16.0));
        }
        if !self.online {
            if let Some(reason) = &self.offline_reason {
                col = col.push(notice(p, &localized!("连接已断开，正在重连。{reason}", "Connection lost. Reconnecting… {reason}", "接続が切れました。再接続中です。{reason}", "Связь потеряна. Восстанавливаем соединение… {reason}"), true)).push(gap(16.0));
            }
        }
        let needle = self.find.as_ref().map(|q| q.trim().to_lowercase()).filter(|q| !q.is_empty());
        let mut prev_article: Option<bool> = None;
        for item in &visible[start..] {
            let article = item.kind != "notice";
            if let Some(was_article) = prev_article {
                col = col.push(gap(if was_article { 34.0 } else { 16.0 }));
            }
            let hit = needle.as_ref().is_some_and(|q| item.text.to_lowercase().contains(q.as_str()));
            col = col.push(if article { self.article(item, hit) } else { notice(p, &item.text, item.level == "error") });
            prev_article = Some(article);
        }
        if prev_article == Some(true) {
            col = col.push(gap(34.0));
        }
        scrollable(container(col).center_x(Fill))
            .id(Id::new(TRANSCRIPT))
            .on_scroll(Message::Scrolled)
            .direction(scrollable::Direction::Vertical(scrollable::Scrollbar::new().width(6).scroller_width(6).margin(2)))
            .style(thin_scroll(p))
            .width(Fill)
            .height(Fill)
            .into()
    }

    fn article<'a>(&'a self, item: &'a Item, hit: bool) -> El<'a> {
        let p = self.pal;
        let assistant = item.kind == "assistant";
        let avatar: El<'a> = if assistant {
            container(ico_sq("moon", p.accent, 15.0)).center(23).style(boxed(Some(p.accent_soft), None, 7.0)).into()
        } else {
            container(t(crate::i18n::tr("你"), 10.0, 16.0).color(p.ink)).center(23).style(boxed(Some(p.hover), None, 7.0)).into()
        };
        let mut header = row![
            container(avatar).padding(pad(0.0, 1.0, 0.0, 0.0)),
            t(if assistant { "OpenMoon" } else { crate::i18n::tr("你") }, 12.0, 19.2).font(BOLD).color(p.ink),
            t(time_label(item.time), 10.0, 16.0).color(p.muted),
        ]
        .spacing(8)
        .align_y(Alignment::Center)
        .height(23);
        if item.interjection {
            header = header.push(t(crate::i18n::tr("插话"), 11.0, 17.6).color(p.muted));
        }
        let body: El<'a> = if assistant {
            let inner: El<'a> = match self.md.get(&item.id) {
                Some(md) => markdown::view_with(md.content.items(), md_settings(p), &self.viewer),
                None => t(item.text.as_str(), 14.0, 27.3).color(p.ink).into(),
            };
            container(inner)
                .padding([16, 19])
                .width(Fill)
                .style(boxed(Some(alpha(p.assistant_bg, p.message_op)), None, 9.0))
                .into()
        } else {
            container(t(item.text.as_str(), 14.0, 27.3).color(p.ink))
                .padding([15, 19])
                .width(Fill)
                .style(boxed(
                    Some(alpha(p.user_bg, p.message_op)),
                    None,
                    Radius { top_left: 3.0, top_right: 10.0, bottom_right: 10.0, bottom_left: 10.0 },
                ))
                .into()
        };
        let actions = |k: f32| -> El<'a> {
            let b = |name: &'static str, msg: Message| -> El<'a> {
                button(container(ico(name, alpha(p.muted, k), 14.0)).center(26))
                    .padding(0)
                    .width(26)
                    .height(26)
                    .style(ghost(p, p.muted, 6.0))
                    .on_press(msg)
                    .into()
            };
            let mut r = row![b("copy", Message::Copy(item.text.clone()))].spacing(3);
            if !assistant {
                r = r.push(b("sliders", Message::Reedit(item.text.clone())));
            }
            r.into()
        };
        let article = column![header, gap(12.0), body, gap(10.0), actions(0.45)].width(Fill);
        let article: El<'a> = if hit {
            container(article).padding(8).style(boxed(None, Some(p.accent), 4.0)).into()
        } else {
            article.into()
        };
        let top = container(actions(1.0)).width(Fill).height(Fill).align_y(iced::Bottom).padding(if hit { 8.0 } else { 0.0 });
        hover(article, top)
    }

    // ---------- 输入区 ----------

    fn composer_view(&self, m: &Metrics) -> El<'_> {
        let p = self.pal;
        let busy = self.snap.busy;
        let ready = self.snap.ready && self.online;
        let error = self.snap.error.as_ref().is_some_and(|e| !e.trim().is_empty()) || !self.online;
        let status = if self.snap.error.as_ref().is_some_and(|e| !e.trim().is_empty()) {
            crate::i18n::tr("初始化失败").to_string()
        } else if !self.online {
            crate::i18n::tr("连接已断开").to_string()
        } else if !self.snap.ready {
            crate::i18n::tr("连接工具…").to_string()
        } else if self.snap.permission.is_some() {
            crate::i18n::tr("等待确认").to_string()
        } else if self.snap.pending > 0 {
            localized!("插话已排队 · {}", "Follow-ups queued: {}", "送信待ちの追記：{} 件", "В очереди: {}", self.snap.pending)
        } else if busy {
            crate::i18n::tr("正在处理").to_string()
        } else {
            crate::i18n::tr("就绪").to_string()
        };
        let mut meta = Vec::new();
        if busy && self.snap.started > 0.0 {
            meta.push(format!("{:.0}s", (epoch() - self.snap.started).max(0.0)));
        }
        let tokens = self.snap.stats["prompt_tokens"].as_i64().unwrap_or(0) + self.snap.stats["completion_tokens"].as_i64().unwrap_or(0);
        if tokens > 0 {
            meta.push(format!("{} tokens", thousands(tokens)));
        }
        let run_status = row![
            dot(if error { p.error } else { p.success }),
            t(status, 10.0, 16.0).color(p.muted),
            t(meta.join(" · "), 10.0, 16.0).color(p.muted),
        ]
        .spacing(7)
        .padding([0, 2])
        .height(29)
        .align_y(Alignment::Center);

        let editor = text_editor(&self.composer)
            .id(Id::new(COMPOSER))
            .placeholder(if busy { crate::i18n::tr("继续输入，插话给OpenMoon…") } else { crate::i18n::tr("输入消息…") })
            .on_action(Message::Edit)
            .key_binding(|kp| {
                if !matches!(kp.status, text_editor::Status::Focused { .. }) {
                    return None;
                }
                if let keyboard::Key::Named(keyboard::key::Named::Enter) = kp.key {
                    if !kp.modifiers.shift() && !kp.modifiers.control() && !kp.modifiers.alt() {
                        return Some(text_editor::Binding::Custom(Message::Send));
                    }
                    return Some(text_editor::Binding::Enter);
                }
                text_editor::Binding::from_key_press(kp)
            })
            .padding([0, 6])
            .size(13)
            .line_height(LineHeight::Absolute(22.1.into()))
            .height(Length::Shrink)
            .min_height(58)
            .max_height(220)
            .style(editor_style(p));

        let mode = match self.snap.execution_permission.as_str() {
            "allow" => crate::i18n::tr("全部允许"),
            "root" => "root",
            _ => crate::i18n::tr("需批准"),
        };
        let chev = |up: bool| ico_w(if up { "chev-up" } else { "chev-down" }, p.muted, 12.0, 1.8);
        let model = button(
            row![dot(p.success), t(clip(&self.snap.model, 22), 12.0, 19.2).wrapping(text::Wrapping::None), chev(false)]
                .spacing(5)
                .align_y(Alignment::Center),
        )
        .padding([5, 8])
        .height(30)
        .style(ghost_fg(p, p.muted, p.ink, 5.0))
        .on_press(Message::Modal(ModalMsg::Settings(Pane::Connection)));
        let mode_open = self.mode_menu;
        let trigger = button(row![ico_w("shield", p.muted, 15.0, 1.8), t(mode, 12.0, 19.2), chev(mode_open)].spacing(5).align_y(Alignment::Center))
            .padding([5, 8])
            .height(30)
            .style(bstyle(p, mode_open.then_some(p.hover), Some(p.hover), if mode_open { p.ink } else { p.muted }, p.ink, None, 5.0))
            .on_press_maybe((!self.mode_busy).then_some(Message::ModeMenu(!mode_open)));
        let current = if self.snap.execution_permission.is_empty() { "ask" } else { self.snap.execution_permission.as_str() };
        let menu = mode_open.then(|| -> El<'_> {
            container(column![
                menu_item(p, crate::i18n::tr("需批准"), current == "ask", None, Message::SetMode("ask")),
                menu_item(p, crate::i18n::tr("全部允许"), current == "allow", None, Message::SetMode("allow")),
                menu_item(p, "root", current == "root", None, Message::SetMode("root")),
            ])
            .padding(5)
            .width(156)
            .style(menu_style(p))
            .into()
        });
        let trigger = widgets::popup(trigger, menu, true, false, 7.0, Message::ModeMenu(false));

        let can_send = ready && (!self.composer.text().trim().is_empty() || !self.attachments.is_empty());
        let send = button(container(ico("arrow", if can_send { p.button_text } else { alpha(p.button_text, 0.38) }, 17.0)).center(31))
            .padding(0)
            .width(31)
            .height(31)
            .style(bstyle(p, Some(p.accent), Some(brighten(p.accent, 1.15)), p.button_text, p.button_text, None, 7.0))
            .on_press_maybe(can_send.then_some(Message::Send));
        let mut toolbar = row![
            icon_button(p, "attach", 17.0, 28.0, Some(Message::Attach)),
            model,
            trigger,
            space::horizontal(),
        ]
        .spacing(4)
        .align_y(Alignment::Center)
        .height(31);
        if !m.mobile && self.win.width > 480.0 {
            toolbar = toolbar.push(container(t(crate::i18n::tr("Enter 发送"), 9.0, 14.4).color(p.muted)).padding(pad(0.0, 8.0, 0.0, 0.0)));
        }
        if busy {
            toolbar = toolbar.push(
                container(
                    button(container(ico("stop", p.ink, 15.0)).center(31))
                        .padding(0)
                        .width(31)
                        .height(31)
                        .style(bstyle(p, Some(p.hover), Some(brighten(p.hover, 1.15)), p.ink, p.ink, None, 7.0))
                        .on_press(Message::Cancel),
                )
                .padding(pad(0.0, 4.0, 0.0, 0.0)),
            );
        }
        toolbar = toolbar.push(send);

        let mut inner = Column::new();
        if !self.attachments.is_empty() {
            let chips = self.attachments.iter().enumerate().map(|(i, (name, _))| -> El<'_> {
                container(
                    row![
                        t(clip(name, 28), 10.0, 16.0).color(p.ink),
                        button(t("×", 12.0, 16.0)).padding([0, 4]).style(ghost(p, p.muted, 3.0)).on_press(Message::RemoveAttachment(i)),
                    ]
                    .spacing(9)
                    .align_y(Alignment::Center),
                )
                .padding(pad(4.0, 7.0, 4.0, 11.0))
                .style(boxed(Some(p.code), Some(p.line), 5.0))
                .into()
            });
            inner = inner.push(container(row(chips).spacing(6).wrap()).padding(pad(0.0, 0.0, 11.0, 0.0)));
        }
        inner = inner.push(editor).push(gap(6.0)).push(toolbar);
        let composer = container(inner).padding(pad(16.0, 14.0, 11.0, 14.0)).width(Fill).style(move |_| container::Style {
            background: Some(alpha(p.surface, p.surface_op).into()),
            border: Border { color: p.line55(), width: 1.0, radius: 10.0.into() },
            shadow: Shadow { color: Color::from_rgba8(36, 41, 32, 0.016), offset: Vector::new(0.0, 3.0), blur_radius: 13.0 },
            ..Default::default()
        });
        let foot = row![
            button(
                row![ico_sq("folder", p.muted, 12.0), t(short_path(&self.snap.workspace), 10.0, 15.0).font(MONO).wrapping(text::Wrapping::None)]
                    .spacing(6)
                    .align_y(Alignment::Center)
            )
            .padding(0)
            .style(ghost_fg(p, p.muted, p.ink, 2.0))
            .on_press(Message::FilesTab),
            space::horizontal(),
            t(crate::i18n::tr("Shift + Enter 换行"), 9.0, 14.4).color(p.muted),
        ]
        .align_y(Alignment::Center)
        .padding(pad(9.0, 2.0, 0.0, 2.0));
        container(
            container(column![run_status, composer, foot])
                .max_width(m.msg_max)
                .padding(pad(0.0, m.wrap_x, m.wrap_bottom, m.wrap_x)),
        )
        .center_x(Fill)
        .into()
    }

    // ---------- 右侧工作区 ----------

    fn inspector_view(&self, m: &Metrics) -> El<'_> {
        let p = self.pal;
        let line = p.line55();
        let tools = self.snap.items.iter().filter(|i| i.kind == "tool").count();
        let tab = |label: &'static str, count: Option<String>, which: Tab| -> El<'_> {
            let sel = self.tab == which;
            let fg = if sel { p.accent } else { p.muted };
            let mut r = row![t(label, 12.0, 19.2).font(if sel { BOLD } else { MEDIUM })].spacing(5).align_y(Alignment::Center);
            if let Some(c) = count {
                r = r.push(t(c, 10.0, 15.0).font(UI));
            }
            button(container(r).center_x(Fill).center_y(34))
                .padding([0, 2])
                .height(34)
                .width(Fill)
                .style(bstyle(p, sel.then_some(p.accent_soft), Some(if sel { p.accent_soft } else { p.hover }), fg, if sel { p.accent } else { p.ink }, None, 7.0))
                .on_press(Message::Tab(which))
                .into()
        };
        let header = container(
            row![
                row![tab(crate::i18n::tr("执行记录"), Some(tools.to_string()), Tab::Activity), tab(crate::i18n::tr("文件"), None, Tab::Files)].spacing(4).width(Fill),
                hgap(12.0),
                icon_button(p, "close", 16.0, 27.0, Some(Message::ToggleInspector)),
            ]
            .align_y(Alignment::Center),
        )
        .padding([0, 17])
        .height(57)
        .center_y(57);
        let body = match self.tab {
            Tab::Activity => self.activity_view(),
            Tab::Files => self.files_view(),
        };
        let footer = container(
            row![
                dot(p.success),
                t(crate::i18n::tr("本机执行"), 9.0, 14.4).color(p.muted),
                space::horizontal(),
                button(t("MCP ↗", 9.0, 14.4)).padding([4, 6]).style(ghost(p, p.muted, 4.0)).on_press(Message::Modal(ModalMsg::Catalog(Kind::Mcp))),
            ]
            .spacing(7)
            .align_y(Alignment::Center),
        )
        .padding([0, 20])
        .height(41)
        .center_y(41);
        row![
            vline(line),
            container(column![header, hline(line), body, hline(p.line), footer])
                .width(Fill)
                .height(Fill)
                .style(bg(alpha(p.sidebar, p.panel_op))),
        ]
        .width(m.inspector)
        .height(Fill)
        .into()
    }

    fn activity_view(&self) -> El<'_> {
        let p = self.pal;
        let rows: Vec<&Item> = self.snap.items.iter().filter(|i| i.kind == "tool" || i.kind == "reasoning").collect();
        let tools: Vec<&&Item> = rows.iter().filter(|i| i.kind == "tool").collect();
        let done = tools.iter().filter(|i| i.status == "done" || i.status == "history").count();
        let mut col = Column::new().push(
            row![
                t(crate::i18n::tr("本次会话"), 10.0, 16.0).color(p.muted),
                space::horizontal(),
                t(if tools.is_empty() { String::new() } else { format!("{done} / {}", tools.len()) }, 10.0, 16.0).font(MONO).color(p.muted),
            ]
            .align_y(Alignment::Center),
        );
        col = col.push(gap(21.0));
        if rows.is_empty() {
            col = col.push(container(t(crate::i18n::tr("暂无执行记录"), 12.0, 19.2).color(p.muted)).center_x(Fill).padding([24, 0]));
        }
        let n = rows.len();
        for (i, item) in rows.into_iter().enumerate() {
            col = col.push(self.activity_entry(item, i + 1 == n));
        }
        let list = scrollable(container(col).padding(pad(18.0, 18.0, 54.0, 18.0)).width(Fill))
            .id(Id::new(ACTIVITY))
            .on_scroll(Message::ActivityScrolled)
            .direction(scrollable::Direction::Vertical(scrollable::Scrollbar::new().width(4).scroller_width(4).margin(1)))
            .style(thin_scroll(p))
            .width(Fill)
            .height(Fill);
        let mut s = stack![list].width(Fill).height(Fill);
        if !self.activity_stick {
            s = s.push(
                container(
                    button(t(crate::i18n::tr("↓ 最新"), 10.0, 16.0))
                        .padding([6, 14])
                        .style(bstyle(p, Some(alpha(p.surface, p.surface_op)), Some(p.hover), p.ink, p.ink, Some(p.line55()), 20.0))
                        .on_press(Message::ActivityBottom),
                )
                .width(Fill)
                .height(Fill)
                .align_x(Alignment::Center)
                .align_y(iced::Bottom)
                .padding(pad(0.0, 0.0, 14.0, 0.0)),
            );
        }
        s.into()
    }

    fn activity_entry<'a>(&'a self, item: &'a Item, last: bool) -> El<'a> {
        let p = self.pal;
        let reasoning = item.kind == "reasoning";
        let open = self.open.contains(&item.id);
        let error = item.status == "error";
        let marker_icon = if reasoning || item.status == "running" {
            "activity"
        } else if error {
            "close"
        } else {
            "check"
        };
        let marker = container(ico_sq(marker_icon, if error { p.error } else { p.success }, 12.0))
            .center(19)
            .style(boxed(Some(p.accent_soft), None, 9.5));
        let name = if reasoning { crate::i18n::tr("思考过程") } else { item.name.as_str() };
        let summary = button(
            row![
                t(name, 12.0, 21.6).font(MONO_BOLD).color(p.ink).width(Fill),
                ico_sq(if open { "chev-open" } else { "chevron" }, p.muted, 11.0),
            ]
            .spacing(6)
            .align_y(Alignment::Center),
        )
        .padding(0)
        .width(Fill)
        .style(|_, _| button::Style::default())
        .on_press(Message::Expand(item.id.clone()));
        let mut content = column![summary].width(Fill);
        if open {
            let pre = |s: String| -> El<'a> {
                container(
                    scrollable(container(t(s, 12.0, 21.6).font(MONO).color(p.ink)).padding(13).width(Fill))
                        .direction(scrollable::Direction::Vertical(scrollable::Scrollbar::new().width(3).scroller_width(3)))
                        .style(thin_scroll(p)),
                )
                .max_height(320)
                .width(Fill)
                .style(boxed(Some(p.code), Some(p.line), 8.0))
                .into()
            };
            let label = |s: &'static str| spaced(s, 11.0, 17.6, 1.0, MEDIUM, p.muted);
            if reasoning {
                content = content.push(gap(13.0)).push(pre(tail(&item.text, 12000)));
            } else {
                let args = api::value_text(&item.arguments);
                let hint = match &item.arguments {
                    Value::Object(o) => o.values().next().map(|v| match v {
                        Value::String(s) => s.clone(),
                        other => other.to_string(),
                    }),
                    _ => None,
                }
                .unwrap_or_else(|| args.clone());
                content = content.push(gap(5.0)).push(t(one_line(&hint, 40), 10.0, 16.0).font(MONO).color(p.muted).wrapping(text::Wrapping::None));
                let output = if !item.output.is_empty() {
                    head_text(&item.output, 12000).0
                } else if item.status == "running" {
                    crate::i18n::tr("等待结果…").into()
                } else {
                    crate::i18n::tr("无输出").into()
                };
                content = content
                    .push(gap(13.0))
                    .push(label(crate::i18n::tr("参数")))
                    .push(gap(7.0))
                    .push(pre(if args.is_empty() { "{}".into() } else { head_text(&args, 12000).0 }))
                    .push(gap(13.0))
                    .push(label(crate::i18n::tr("返回")))
                    .push(gap(7.0))
                    .push(pre(output))
                    .push(gap(13.0));
                if item.truncated {
                    content = content.push(t(crate::i18n::tr("显示前 120,000 字符。"), 10.0, 16.0).color(p.muted));
                }
            }
        }
        let status = match item.status.as_str() {
            "done" => crate::i18n::tr("完成"),
            "running" => crate::i18n::tr("执行中"),
            "error" => crate::i18n::tr("失败"),
            "cancelled" => crate::i18n::tr("已取消"),
            "history" => crate::i18n::tr("已归档"),
            _ => "",
        };
        let mut timing = time_label(item.time);
        if let Some(e) = item.elapsed {
            timing.push_str(&format!(" · {e:.2}s"));
        }
        timing.push_str("  ");
        timing.push_str(status);
        content = content.push(gap(3.0)).push(t(timing, 11.0, 17.6).color(p.muted));
        let body = row![hgap(9.0), vline(if last { Color::TRANSPARENT } else { p.line }), container(content).padding(pad(0.0, 0.0, 19.0, 20.0)).width(Fill)];
        container(stack![body, container(marker).padding(pad(1.0, 0.0, 0.0, 0.0))]).padding(pad(0.0, 0.0, 0.0, 1.0)).into()
    }

    fn files_view(&self) -> El<'_> {
        let p = self.pal;
        let Some(b) = &self.browse else {
            return container(t(self.browse_error.as_deref().unwrap_or(crate::i18n::tr("正在读取…")), 12.0, 19.2).color(p.muted))
                .padding([21, 20])
                .into();
        };
        let toolbar = row![
            text_icon_button(p, "↑", 27.0, (!b.parent.is_empty()).then(|| Message::FileNav(b.parent.clone()))),
            t(clip(&b.path, 44), 10.0, 15.0).font(MONO).color(p.muted).width(Fill).wrapping(text::Wrapping::None),
            text_icon_button(p, "↻", 27.0, Some(Message::FileNav(b.path.clone()))),
        ]
        .spacing(8)
        .align_y(Alignment::Center);
        let use_dir = button(container(t(if b.current { crate::i18n::tr("当前工作目录") } else { crate::i18n::tr("设置为工作目录") }, 12.0, 17.0).font(MEDIUM)).center_x(Fill))
            .padding([9, 11])
            .width(Fill)
            .style(bstyle(p, Some(p.surface), Some(p.hover), p.muted, p.ink, Some(p.line), 7.0))
            .on_press_maybe((!b.current && !self.browse_busy).then_some(Message::UseDir));
        let mut list = Column::new();
        if b.entries.is_empty() {
            list = list.push(container(t(crate::i18n::tr("目录为空"), 12.0, 19.2).color(p.muted)).center_x(Fill).padding([24, 0]));
        }
        for e in &b.entries {
            let selected = self.preview.as_ref().is_some_and(|v| v.row == e.path);
            let fg = if selected { p.accent } else { p.ink };
            let row_btn = button(
                row![ico(if e.directory { "folder" } else { "file" }, p.muted, 15.0), t(clip(&e.name, 40), 11.0, 16.0).font(MONO).wrapping(text::Wrapping::None)]
                    .spacing(10)
                    .align_y(Alignment::Center),
            )
            .padding([9, 7])
            .width(Fill)
            .style(bstyle(p, selected.then_some(p.hover), Some(p.hover), fg, if selected { p.accent } else { p.ink }, None, 3.0))
            .on_press(Message::FileOpen(e.path.clone(), e.name.clone(), e.directory));
            list = list.push(column![row_btn, hline(p.line55())]);
            if selected {
                if let Some(v) = &self.preview {
                    list = list.push(self.preview_view(v));
                }
            }
        }
        scrollable(column![toolbar, gap(16.0), use_dir, gap(12.0), list].padding([21, 20]).width(Fill))
            .direction(scrollable::Direction::Vertical(scrollable::Scrollbar::new().width(4).scroller_width(4).margin(1)))
            .style(thin_scroll(p))
            .width(Fill)
            .height(Fill)
            .into()
    }

    fn preview_view<'a>(&'a self, v: &'a Preview) -> El<'a> {
        let p = self.pal;
        let text_el: El<'a> = t(if v.text.is_empty() && !v.loaded { crate::i18n::tr("正在读取…") } else if v.text.is_empty() { crate::i18n::tr("（空文件）") } else { v.text.as_str() }, 11.0, 18.15)
            .font(MONO)
            .color(p.ink)
            .into();
        let body = container(
            scrollable(container(text_el).padding(15).width(Fill))
                .id(Id::new(PREVIEW))
                .on_scroll(Message::PreviewScrolled)
                .direction(scrollable::Direction::Vertical(scrollable::Scrollbar::new().width(3).scroller_width(3)))
                .style(thin_scroll(p)),
        )
        .max_height(240f32.min(self.win.height * 0.28))
        .width(Fill)
        .style(boxed(Some(p.code), Some(p.line), 5.0));
        container(column![
            gap(4.0),
            row![t(clip(&v.name, 40), 10.0, 15.0).font(MONO).color(p.ink).width(Fill), icon_button(p, "close", 16.0, 27.0, Some(Message::ClosePreview))]
                .align_y(Alignment::Center),
            gap(4.0),
            body,
            gap(4.0),
            button(t(crate::i18n::tr("引用到输入框 ↗"), 11.0, 17.6))
                .padding([4, 6])
                .style(ghost(p, p.accent, 4.0))
                .on_press_maybe(v.loaded.then(|| Message::Reference(v.path.clone()))),
        ])
        .padding(pad(0.0, 6.0, 8.0, 6.0))
        .into()
    }

    // ---------- 执行确认 ----------

    fn permission_view(&self) -> Option<El<'_>> {
        let perm = self.snap.permission.as_ref()?;
        let p = self.pal;
        let detail = head_text(&api::value_text(&perm.detail), 6000).0;
        let mut body = column![
            row![
                container(ico("terminal", p.accent, 19.0)).center(42).style(boxed(None, Some(p.line), 9.0)),
                column![spaced(crate::i18n::tr("执行确认"), 9.0, 13.0, 1.6, UI, p.muted), gap(4.0), t(crate::i18n::tr(perm.action.as_str()), 17.0, 27.2).font(MEDIUM).color(p.ink)],
            ]
            .spacing(14)
            .align_y(Alignment::Center),
            gap(23.0),
            container(
                scrollable(container(t(detail, 12.0, 21.6).font(MONO).color(p.ink)).padding(16).width(Fill))
                    .style(thin_scroll(p)),
            )
            .max_height(260)
            .width(Fill)
            .style(boxed(Some(p.code), Some(p.line), 6.0)),
            gap(15.0),
        ];
        if perm.root {
            body = body.push(t(crate::i18n::tr("root 密码"), 11.0, 17.6).color(p.muted)).push(gap(6.0)).push(
                text_input(crate::i18n::tr("只用于这一次"), &self.root_password)
                    .id(Id::new(ROOT_PASSWORD))
                    .secure(true)
                    .on_input(Message::RootPassword)
                    .on_submit(Message::SubmitRoot)
                    .size(12)
                    .padding([9, 12])
                    .style(field_input(p)),
            );
        } else {
            body = body.push(t(crate::i18n::tr("仅批准这一次操作"), 10.0, 16.0).color(p.muted));
        }
        body = body.push(gap(24.0)).push(
            row![
                space::horizontal(),
                button(t(crate::i18n::tr("拒绝"), 12.0, 19.2))
                    .padding([10, 19])
                    .style(bstyle(p, Some(p.hover), Some(brighten(p.hover, 1.15)), p.ink, p.ink, Some(p.line), 6.0))
                    .on_press(Message::Permit(false)),
                button(t(if perm.root { crate::i18n::tr("以 root 执行") } else { crate::i18n::tr("允许执行") }, 12.0, 19.2))
                    .padding([9, 18])
                    .style(bstyle(p, Some(p.accent), Some(brighten(p.accent, 1.15)), p.button_text, p.button_text, None, 6.0))
                    .on_press(if perm.root { Message::SubmitRoot } else { Message::Permit(true) }),
            ]
            .spacing(10),
        );
        let dialog = container(body).padding(28).width(580).style(move |_| container::Style {
            background: Some(alpha(p.surface, p.surface_op).into()),
            border: Border { color: p.line, width: 1.0, radius: 13.0.into() },
            shadow: Shadow { color: alpha(p.shadow_color, 0.55), offset: Vector::new(0.0, 20.0), blur_radius: 90.0 },
            ..Default::default()
        });
        Some(
            iced::widget::opaque(
                container(dialog)
                    .center(Fill)
                    .padding(20)
                    .style(bg(alpha(p.shadow_color, 0.5))),
            ),
        )
    }
}

fn notice<'a>(p: Pal, s: &str, error: bool) -> El<'a> {
    let c = if error { p.error } else { p.muted };
    row![
        container(Space::new()).width(2).height(Fill).style(bg(if error { p.error } else { p.line })),
        container(t(s.to_string(), 12.0, 19.2).color(c)).padding([7, 12]).width(Fill),
    ]
    .height(Length::Shrink)
    .into()
}

fn thousands(n: i64) -> String {
    let s = n.to_string();
    let mut out = String::new();
    for (i, ch) in s.chars().enumerate() {
        if i > 0 && (s.len() - i) % 3 == 0 {
            out.push(',');
        }
        out.push(ch);
    }
    out
}

fn ghost_fg(p: Pal, fg: Color, hover_fg: Color, radius: f32) -> impl Fn(&Theme, button::Status) -> button::Style {
    bstyle(p, None, Some(p.hover), fg, hover_fg, None, radius)
}

fn plain_input(p: Pal) -> impl Fn(&Theme, text_input::Status) -> text_input::Style {
    move |_, _| text_input::Style {
        background: Color::TRANSPARENT.into(),
        border: Border::default(),
        icon: p.muted,
        placeholder: p.muted,
        value: p.ink,
        selection: p.selection,
    }
}

fn field_input(p: Pal) -> impl Fn(&Theme, text_input::Status) -> text_input::Style {
    move |_, status| text_input::Style {
        background: p.surface.into(),
        border: Border {
            color: if matches!(status, text_input::Status::Focused { .. }) { p.accent } else { p.line },
            width: 1.0,
            radius: 5.0.into(),
        },
        icon: p.muted,
        placeholder: p.muted,
        value: p.ink,
        selection: p.selection,
    }
}

fn editor_style(p: Pal) -> impl Fn(&Theme, text_editor::Status) -> text_editor::Style {
    move |_, _| text_editor::Style {
        background: Color::TRANSPARENT.into(),
        border: Border::default(),
        placeholder: p.muted,
        value: p.ink,
        selection: p.selection,
    }
}

fn thin_scroll(p: Pal) -> impl Fn(&Theme, scrollable::Status) -> scrollable::Style {
    move |theme, status| {
        let mut s = scrollable::default(theme, status);
        let hovered = matches!(status, scrollable::Status::Hovered { .. } | scrollable::Status::Dragged { .. });
        // scrollbar-color: var(--line) transparent
        let thumb = if hovered { alpha(p.muted, 0.6) } else { p.line };
        for rail in [&mut s.vertical_rail, &mut s.horizontal_rail] {
            rail.background = None;
            rail.border = Border::default();
            rail.scroller.border = border::rounded(3);
            rail.scroller.background = thumb.into();
        }
        s.container = container::Style::default();
        s
    }
}
