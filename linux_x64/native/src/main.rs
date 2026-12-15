//! OpenMoon原生桌面客户端：iced + wgpu GPU 渲染，后端沿用本机 Python 工作台服务。
#[macro_use]
mod i18n;
mod anim;
mod api;
mod style;
mod view;
mod widgets;

use anim::button;
use api::{Client, Item, Session, Snapshot};
use iced::animation::{Animation, Easing};
use iced::futures::channel::mpsc::Sender;
use iced::widget::{
    Column, Id, center, container, hover, markdown, operation, scrollable, space, svg,
    text, text_editor, text_input,
};
use iced::{
    Alignment, Color, Element, Fill, Font, Length, Padding, Size, Subscription, Task, Theme, border, event,
    keyboard, window,
};
use serde_json::{Value, json};
use std::collections::{HashMap, HashSet};
use std::path::PathBuf;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
use style::Pal;

const PAGE: usize = 120;
const TRANSCRIPT: &str = "transcript";
const RENAME: &str = "rename";
const UI: Font = Font::with_name("Noto Sans CJK SC");
const BOLD: Font = Font { weight: iced::font::Weight::Bold, ..UI };
const MEDIUM: Font = Font { weight: iced::font::Weight::Medium, ..UI };
// 网页版 --mono（"JetBrains Mono",…,monospace）在 WebKitGTK 里经 fontconfig 落到 Noto Sans Mono CJK SC：
// 半角 0.5em 等宽，中文和正文同一套字形。
const MONO: Font = Font::with_name("Noto Sans Mono CJK SC");
const MONO_BOLD: Font = Font { weight: iced::font::Weight::Bold, ..MONO };
const FONT_FILES: &[&str] = &[
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Medium.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc",
];
const SESSION_SEARCH: &str = "session-search";
const FIND: &str = "find";
const COMPOSER: &str = "composer";
const ACTIVITY: &str = "activity";
const PREVIEW: &str = "preview";
const ROOT_PASSWORD: &str = "root-password";

fn main() -> iced::Result {
    let prefs = Prefs::load();
    let client = Client::discover();
    // iced 的窗口尺寸按逻辑像素算，会被缩放比例放大；反算回去，保证物理尺寸不随缩放变化。
    let z = prefs.zoom;
    let mut app = iced::application(move || App::boot(client.clone(), prefs.clone()), App::update, App::view)
        .title(App::title)
        .subscription(App::subscription)
        .theme(App::theme)
        .scale_factor(App::scale)
        .default_font(UI)
        .antialiasing(true)
        .window(window::Settings {
            size: Size::new(1440.0 / z, 940.0 / z),
            min_size: Some(Size::new(520.0 / z, 420.0 / z)),
            platform_specific: window::settings::PlatformSpecific {
                application_id: "openmoon".into(),
                ..Default::default()
            },
            ..Default::default()
        });
    for path in FONT_FILES {
        if let Ok(bytes) = std::fs::read(path) {
            app = app.font(bytes);
        }
    }
    app.run()
}

// ---------- 本地偏好（缩放、侧栏开合） ----------

#[derive(Debug, Clone)]
struct Prefs {
    zoom: f32,
    sidebar: bool,
    inspector: bool,
}

impl Prefs {
    fn path() -> PathBuf {
        api::home().join(".config/openmoon/native.json")
    }
    fn load() -> Self {
        let v: Value = std::fs::read_to_string(Self::path())
            .ok()
            .and_then(|s| serde_json::from_str(&s).ok())
            .unwrap_or(Value::Null);
        i18n::select(v["language"].as_str().unwrap_or("zh-CN"));
        Self {
            zoom: v["zoom"].as_f64().unwrap_or(1.0).clamp(0.5, 2.5) as f32,
            sidebar: v["sidebar"].as_bool().unwrap_or(true),
            inspector: v["inspector"].as_bool().unwrap_or(true),
        }
    }
    fn save(&self) {
        let path = Self::path();
        if let Some(dir) = path.parent() {
            let _ = std::fs::create_dir_all(dir);
        }
        let tmp = path.with_extension("json.tmp");
        if std::fs::write(&tmp, json!({"language": i18n::language(), "zoom": self.zoom, "sidebar": self.sidebar, "inspector": self.inspector}).to_string()).is_ok() {
            let _ = std::fs::rename(tmp, path);
        }
    }
}

// ---------- Markdown ----------

struct Md {
    text: String,
    content: markdown::Content,
}

// ---------- 应用状态 ----------

struct App {
    client: Option<Client>,
    fatal: Option<String>,
    snap: Snapshot,
    online: bool,
    offline_reason: Option<String>,
    sessions: Vec<Session>,
    md: HashMap<String, Md>,
    composer: text_editor::Content,
    last_sent: Option<String>,
    sidebar: Animation<bool>,
    now: Instant,
    zoom: f32,
    pal: Pal,
    theme: Theme,
    look: String,
    viewer: view::MdViewer,
    open: HashSet<String>,
    stick: bool,
    shown: usize,
    toast: Option<(u64, String)>,
    seq: u64,
    renaming: Option<(String, String)>,
    deleting: Option<String>,
    root_password: String,
    win: Size,
    aurora: Option<svg::Handle>,
    aurora_key: String,
    orbit: svg::Handle,
    inspector: Animation<bool>,
    mobile_nav: Animation<bool>,
    tab: Tab,
    browse: Option<Browse>,
    browse_error: Option<String>,
    browse_busy: bool,
    browse_seq: u64,
    preview: Option<Preview>,
    preview_seq: u64,
    session_query: String,
    session_menu: Option<String>,
    mode_menu: bool,
    mode_busy: bool,
    find: Option<String>,
    attachments: Vec<(String, String)>,
    activity_stick: bool,
    modal: Option<view::modal::Modal>,
    modal_seq: u64,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Tab {
    Activity,
    Files,
}

#[derive(Debug, Clone)]
struct Entry {
    name: String,
    path: String,
    directory: bool,
}

#[derive(Debug, Clone)]
struct Browse {
    path: String,
    parent: String,
    current: bool,
    outside: bool,
    entries: Vec<Entry>,
}

impl Browse {
    fn from_value(v: &Value) -> Self {
        let s = |k: &str| v[k].as_str().unwrap_or("").to_string();
        Self {
            path: s("path"),
            parent: s("parent"),
            current: v["current"].as_bool().unwrap_or(false),
            outside: v["outsideWorkspace"].as_bool().unwrap_or(false),
            entries: v["entries"]
                .as_array()
                .map(|rows| {
                    rows.iter()
                        .map(|r| Entry {
                            name: r["name"].as_str().unwrap_or("").to_string(),
                            path: r["path"].as_str().unwrap_or("").to_string(),
                            directory: r["directory"].as_bool().unwrap_or(false),
                        })
                        .collect()
                })
                .unwrap_or_default(),
        }
    }
}

#[derive(Debug, Clone)]
struct Preview {
    /// 文件列表里那一行的 path（用来定位插入位置）
    row: String,
    /// 服务端返回的相对工作目录路径（引用到输入框用）
    path: String,
    name: String,
    text: String,
    next: i64,
    more: bool,
    loading: bool,
    loaded: bool,
    seq: u64,
}

#[derive(Debug, Clone)]
enum Message {
    Snapshot(Box<Snapshot>),
    Offline(String),
    Rebind(Client),
    Sessions(Result<Vec<Session>, String>),
    Acted(&'static str, Result<Value, String>),
    ToggleSidebar,
    Tick(Instant),
    StatusSecond,
    Zoom(f32),
    ZoomStep(i32),
    ZoomReset,
    Hotkey(keyboard::Key, keyboard::Modifiers),
    Edit(text_editor::Action),
    Send,
    Cancel,
    NewChat,
    Load(String),
    StartRename(String, String),
    RenameDraft(String),
    CommitRename,
    AskDelete(String),
    Delete(String),
    Dismiss,
    Permit(bool),
    RootPassword(String),
    SubmitRoot,
    Expand(String),
    Copy(String),
    Link(String),
    Scrolled(scrollable::Viewport),
    Bottom,
    More,
    Toast(u64),
    Retry,
    Resized(Size),
    ToggleInspector,
    Tab(Tab),
    FilesTab,
    FileNav(String),
    Browsed(u64, Result<Value, String>),
    FileOpen(String, String, bool),
    Previewed(u64, Result<Value, String>),
    PreviewScrolled(scrollable::Viewport),
    ClosePreview,
    Reference(String),
    UseDir,
    ActivityScrolled(scrollable::Viewport),
    ActivityBottom,
    SessionQuery(String),
    SessionMenu(Option<String>),
    RefreshSessions,
    ModeMenu(bool),
    SetMode(&'static str),
    Find,
    FindQuery(String),
    Export,
    Exported(Result<String, String>),
    Reedit(String),
    Attach,
    Attached(Result<Vec<(String, String)>, String>),
    RemoveAttachment(usize),
    Modal(view::modal::Msg),
}

fn drawer(open: bool, motion: f32) -> Animation<bool> {
    Animation::new(open)
        .duration(Duration::from_millis((300.0 / motion.max(0.25)) as u64))
        .easing(Easing::EaseOutQuart)
}

/// 阻塞调用放到独立线程，不占 UI 线程，也不占执行器。
fn blocking<T: Send + 'static>(
    f: impl FnOnce() -> Result<T, String> + Send + 'static,
) -> impl std::future::Future<Output = Result<T, String>> + Send + 'static {
    let (tx, rx) = iced::futures::channel::oneshot::channel();
    std::thread::spawn(move || {
        let _ = tx.send(f());
    });
    async move { rx.await.unwrap_or_else(|_| Err(crate::i18n::tr("后台线程意外退出").into())) }
}

fn debug_log() -> bool {
    static LOG: std::sync::OnceLock<bool> = std::sync::OnceLock::new();
    *LOG.get_or_init(|| std::env::var_os("OPENMOON_FRAME_LOG").is_some())
}

fn epoch() -> f64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs_f64()).unwrap_or(0.0)
}


/// 按显示宽度截断（中日韩字符算 2）。
fn clip(s: &str, units: usize) -> String {
    let mut used = 0;
    let mut out = String::new();
    for ch in s.chars() {
        let w = if ch.is_ascii() { 1 } else { 2 };
        if used + w > units {
            out.push('…');
            return out;
        }
        used += w;
        out.push(ch);
    }
    out
}

fn one_line(s: &str, units: usize) -> String {
    clip(&s.split_whitespace().collect::<Vec<_>>().join(" "), units)
}

fn head_text(s: &str, chars: usize) -> (String, bool) {
    match s.char_indices().nth(chars) {
        Some((i, _)) => (s[..i].to_string(), true),
        None => (s.to_string(), false),
    }
}

fn tail(s: &str, chars: usize) -> String {
    let n = s.chars().count();
    if n <= chars { s.to_string() } else { format!("…{}", s.chars().skip(n - chars).collect::<String>()) }
}

fn reap(child: std::io::Result<std::process::Child>) -> std::io::Result<()> {
    let mut child = child?;
    std::thread::spawn(move || {
        let _ = child.wait();
    });
    Ok(())
}

impl App {
    fn boot(client: Result<Client, String>, prefs: Prefs) -> (Self, Task<Message>) {
        let pal = Pal::default();
        let (client, fatal) = match client {
            Ok(c) => (Some(c), None),
            Err(e) => (None, Some(e)),
        };
        let app = Self {
            client,
            fatal,
            snap: Snapshot { revision: -1, ..Default::default() },
            online: false,
            offline_reason: None,
            sessions: Vec::new(),
            md: HashMap::new(),
            composer: text_editor::Content::new(),
            last_sent: None,
            sidebar: drawer(prefs.sidebar, pal.motion),
            now: Instant::now(),
            zoom: prefs.zoom,
            pal,
            theme: pal.theme(),
            look: String::new(),
            viewer: view::MdViewer { pal },
            open: HashSet::new(),
            stick: true,
            shown: PAGE,
            toast: None,
            seq: 0,
            renaming: None,
            deleting: None,
            root_password: String::new(),
            win: Size::new(1440.0, 900.0),
            aurora: None,
            aurora_key: String::new(),
            orbit: view::orbit_svg(&pal),
            inspector: drawer(prefs.inspector, pal.motion),
            mobile_nav: drawer(false, pal.motion),
            tab: Tab::Activity,
            browse: None,
            browse_error: None,
            browse_busy: false,
            browse_seq: 0,
            preview: None,
            preview_seq: 0,
            session_query: String::new(),
            session_menu: None,
            mode_menu: false,
            mode_busy: false,
            find: None,
            attachments: Vec::new(),
            activity_stick: true,
            modal: None,
            modal_seq: 0,
        };
        let task = Task::batch([app.load_sessions(), measure_window()]);
        (app, task)
    }

    fn title(&self) -> String {
        if self.snap.title.is_empty() { "OpenMoon".into() } else { format!("{} — OpenMoon", i18n::title(&self.snap.title)) }
    }

    fn theme(&self) -> Theme {
        self.theme.clone()
    }

    fn scale(&self) -> f32 {
        self.zoom
    }

    fn subscription(&self) -> Subscription<Message> {
        let mut subs = vec![event::listen_with(global_event)];
        if let Some(c) = &self.client {
            subs.push(Subscription::run_with(c.clone(), poll));
        }
        if self.sidebar.is_animating(self.now) || self.inspector.is_animating(self.now) || self.mobile_nav.is_animating(self.now) || self.modal_animating() {
            subs.push(window::frames().map(Message::Tick));
        }
        if self.snap.busy && self.snap.started > 0.0 {
            subs.push(Subscription::run(status_clock));
        }
        Subscription::batch(subs)
    }

    fn save_prefs(&self) {
        Prefs { zoom: self.zoom, sidebar: self.sidebar.value(), inspector: self.inspector.value() }.save();
    }

    fn load_sessions(&self) -> Task<Message> {
        let Some(c) = self.client.clone() else { return Task::none() };
        Task::perform(blocking(move || c.sessions()), Message::Sessions)
    }

    fn act(&self, op: &'static str, body: Value) -> Task<Message> {
        let Some(c) = self.client.clone() else { return Task::none() };
        Task::perform(blocking(move || c.post(op, body)), move |r| Message::Acted(op, r))
    }

    fn flash(&mut self, msg: String, ms: u64) -> Task<Message> {
        self.seq += 1;
        let seq = self.seq;
        self.toast = Some((seq, msg));
        Task::perform(
            blocking(move || {
                std::thread::sleep(Duration::from_millis(ms));
                Ok(())
            }),
            move |_: Result<(), String>| Message::Toast(seq),
        )
    }

    fn notify(&mut self, msg: String) -> Task<Message> {
        self.flash(msg, 3600)
    }

    fn set_zoom(&mut self, z: f32) -> Task<Message> {
        let mut z = (z.clamp(0.5, 2.5) * 100.0).round() / 100.0;
        if (z - 1.0).abs() < 0.03 {
            z = 1.0;
        }
        if (z - self.zoom).abs() < f32::EPSILON {
            return Task::none();
        }
        self.zoom = z;
        self.save_prefs();
        let toast = self.flash(localized!("缩放 {}%", "Zoom: {}%", "表示倍率：{}%", "Масштаб: {}%", (z * 100.0).round() as i32), 1100);
        Task::batch([toast, measure_window()])
    }

    fn update(&mut self, message: Message) -> Task<Message> {
        if debug_log() && !matches!(message, Message::Tick(_) | Message::StatusSecond | Message::Snapshot(_)) {
            eprintln!("msg {message:?}");
        }
        match message {
            Message::Snapshot(s) => self.apply(*s),
            Message::Offline(reason) => {
                self.online = false;
                self.offline_reason = Some(reason);
                Task::none()
            }
            Message::Rebind(c) => {
                if self.client.as_ref() != Some(&c) {
                    self.client = Some(c);
                    self.fatal = None;
                    return self.load_sessions();
                }
                Task::none()
            }
            Message::Sessions(Ok(list)) => {
                self.sessions = list;
                Task::none()
            }
            Message::Sessions(Err(e)) => self.notify(localized!("会话列表读取失败：{e}", "Couldn’t load chats: {e}", "チャット一覧を取得できません：{e}", "Не удалось загрузить чаты: {e}")),
            Message::Acted(op, Ok(_)) => {
                if op == "send" {
                    self.last_sent = None;
                }
                match op {
                    "new" | "load" => {
                        self.md.clear();
                        self.open.clear();
                        self.shown = PAGE;
                        self.stick = true;
                        self.load_sessions()
                    }
                    "rename" | "delete" => self.load_sessions(),
                    "execution-permission" => {
                        self.mode_busy = false;
                        Task::none()
                    }
                    "set-workspace" => {
                        let path = self.browse.as_ref().map(|b| b.path.clone()).unwrap_or_default();
                        let toast = self.flash(crate::i18n::tr("已切换工作目录").into(), 1800);
                        Task::batch([toast, self.browse_to(path)])
                    }
                    _ => Task::none(),
                }
            }
            Message::Acted(op, Err(e)) => {
                match op {
                    "execution-permission" => self.mode_busy = false,
                    "set-workspace" => self.browse_busy = false,
                    _ => {}
                }
                if op == "send" {
                    if let Some(text) = self.last_sent.take() {
                        if self.composer.is_empty() {
                            self.composer = text_editor::Content::with_text(&text);
                        }
                    }
                }
                self.notify(e)
            }
            Message::ToggleSidebar => {
                self.now = Instant::now();
                if view::metrics(self.win.width).mobile {
                    let next = !self.mobile_nav.value();
                    self.mobile_nav.go_mut(next, self.now);
                    return Task::none();
                }
                let next = !self.sidebar.value();
                self.sidebar.go_mut(next, self.now);
                self.save_prefs();
                Task::none()
            }
            Message::StatusSecond => Task::none(), // Refresh elapsed time even without new snapshots.
            Message::Tick(now) => {
                // OPENMOON_FRAME_LOG=1 时打印动画帧间隔，用来实测帧率。
                if debug_log() {
                    eprintln!("frame {:.2}ms", now.saturating_duration_since(self.now).as_secs_f64() * 1000.0);
                }
                self.now = now;
                Task::none()
            }
            Message::Zoom(lines) => self.set_zoom(self.zoom * 1.1f32.powf(lines.clamp(-4.0, 4.0))),
            Message::ZoomStep(d) => self.set_zoom(self.zoom * 1.1f32.powi(d)),
            Message::ZoomReset => self.set_zoom(1.0),
            Message::Hotkey(key, m) => self.hotkey(key, m),
            Message::Edit(action) => {
                self.composer.perform(action);
                Task::none()
            }
            Message::Send => self.send(),
            Message::Cancel => self.act("cancel", json!({})),
            Message::NewChat => {
                if self.snap.busy {
                    return self.notify(crate::i18n::tr("先停止当前任务再开新对话").into());
                }
                self.act("new", json!({}))
            }
            Message::Load(path) => {
                if self.snap.session_path.as_deref() == Some(path.as_str()) {
                    return Task::none();
                }
                if self.snap.busy {
                    return self.notify(crate::i18n::tr("先停止当前任务再切换对话").into());
                }
                self.act("load", json!({"path": path}))
            }
            Message::StartRename(path, title) => {
                self.deleting = None;
                self.renaming = Some((path, title));
                operation::focus(Id::new(RENAME))
            }
            Message::RenameDraft(s) => {
                if let Some(r) = &mut self.renaming {
                    r.1 = s;
                }
                Task::none()
            }
            Message::CommitRename => {
                if let Some((path, title)) = self.renaming.take() {
                    let title = title.trim().to_string();
                    if !title.is_empty() {
                        return self.act("rename", json!({"path": path, "title": title}));
                    }
                }
                Task::none()
            }
            Message::AskDelete(path) => {
                self.renaming = None;
                self.deleting = Some(path);
                Task::none()
            }
            Message::Delete(path) => {
                self.deleting = None;
                self.act("delete", json!({"path": path}))
            }
            Message::Dismiss => {
                self.renaming = None;
                self.deleting = None;
                Task::none()
            }
            Message::Permit(allow) => {
                let Some(id) = self.snap.permission.as_ref().map(|p| p.id.clone()) else { return Task::none() };
                self.act("permission", json!({"id": id, "allow": allow}))
            }
            Message::RootPassword(s) => {
                self.root_password = s;
                Task::none()
            }
            Message::SubmitRoot => {
                let Some(id) = self.snap.permission.as_ref().map(|p| p.id.clone()) else { return Task::none() };
                if self.root_password.is_empty() {
                    return Task::none();
                }
                let password = std::mem::take(&mut self.root_password);
                self.act("root-password", json!({"id": id, "password": password}))
            }
            Message::Expand(id) => {
                if !self.open.remove(&id) {
                    self.open.insert(id);
                }
                Task::none()
            }
            Message::Copy(s) => {
                let toast = self.flash(crate::i18n::tr("已复制").into(), 1200);
                Task::batch([iced::clipboard::write(s), toast])
            }
            Message::Link(url) => {
                if url.starts_with("http://") || url.starts_with("https://") {
                    if let Err(e) = reap(std::process::Command::new("xdg-open").arg(&url).spawn()) {
                        return self.notify(localized!("打不开链接：{e}", "Can’t open link: {e}", "リンクを開けません：{e}", "Не удалось открыть ссылку: {e}"));
                    }
                }
                Task::none()
            }
            Message::Scrolled(v) => {
                let rest = v.content_bounds().height - v.bounds().height - v.absolute_offset().y;
                self.stick = rest < 48.0;
                Task::none()
            }
            Message::Bottom => {
                self.stick = true;
                operation::snap_to_end(Id::new(TRANSCRIPT))
            }
            Message::More => {
                self.shown += PAGE;
                Task::none()
            }
            Message::Toast(seq) => {
                if self.toast.as_ref().is_some_and(|t| t.0 == seq) {
                    self.toast = None;
                }
                Task::none()
            }
            Message::Modal(msg) => self.modal_update(msg),
            Message::Resized(size) => {
                self.win = size;
                self.refresh_aurora();
                Task::none()
            }
            Message::ToggleInspector => {
                self.now = Instant::now();
                let next = !self.inspector.value();
                self.inspector.go_mut(next, self.now);
                self.save_prefs();
                if next && self.tab == Tab::Files && self.browse.is_none() {
                    return self.browse_to(String::new());
                }
                Task::none()
            }
            Message::Tab(tab) => {
                self.tab = tab;
                if tab == Tab::Files && self.browse.is_none() {
                    return self.browse_to(String::new());
                }
                Task::none()
            }
            Message::FilesTab => {
                self.tab = Tab::Files;
                let mut tasks = vec![];
                if !self.inspector.value() {
                    self.now = Instant::now();
                    self.inspector.go_mut(true, self.now);
                    self.save_prefs();
                }
                if self.browse.is_none() {
                    tasks.push(self.browse_to(String::new()));
                }
                Task::batch(tasks)
            }
            Message::FileNav(path) => self.browse_to(path),
            Message::Browsed(seq, r) => {
                if seq != self.browse_seq {
                    return Task::none();
                }
                self.browse_busy = false;
                match r {
                    Ok(v) => {
                        self.browse = Some(Browse::from_value(&v));
                        self.browse_error = None;
                        Task::none()
                    }
                    Err(e) => {
                        if self.browse.is_none() {
                            self.browse_error = Some(e.clone());
                        }
                        self.notify(e)
                    }
                }
            }
            Message::FileOpen(path, name, directory) => {
                if directory {
                    return self.browse_to(path);
                }
                if self.browse.as_ref().is_some_and(|b| b.outside) {
                    return self.notify(crate::i18n::tr("请先点击上方的“设置为工作目录”再预览文件").into());
                }
                if self.preview.as_ref().is_some_and(|p| p.row == path) {
                    self.preview = None;
                    return Task::none();
                }
                self.preview_seq += 1;
                self.preview = Some(Preview {
                    row: path.clone(),
                    path: path.clone(),
                    name,
                    text: String::new(),
                    next: 0,
                    more: false,
                    loading: true,
                    loaded: false,
                    seq: self.preview_seq,
                });
                self.load_preview_page()
            }
            Message::Previewed(seq, r) => {
                let Some(pv) = self.preview.as_mut().filter(|p| p.seq == seq) else { return Task::none() };
                pv.loading = false;
                match r {
                    Ok(v) => {
                        pv.loaded = true;
                        if let Some(path) = v["path"].as_str() {
                            pv.path = path.to_string();
                        }
                        pv.text.push_str(v["text"].as_str().unwrap_or(""));
                        pv.next += 1;
                        // 保留最多 512 KB，再多就不往下读了。
                        pv.more = v["more"].as_bool().unwrap_or(false) && pv.text.len() < 512 * 1024;
                        Task::none()
                    }
                    Err(e) => {
                        pv.loaded = true;
                        if pv.text.is_empty() {
                            pv.text = e.clone();
                        }
                        pv.more = false;
                        Task::none()
                    }
                }
            }
            Message::PreviewScrolled(v) => {
                let rest = v.content_bounds().height - v.bounds().height - v.absolute_offset().y;
                if rest < 120.0 && self.preview.as_ref().is_some_and(|p| p.more && !p.loading) {
                    return self.load_preview_page();
                }
                Task::none()
            }
            Message::ClosePreview => {
                self.preview = None;
                Task::none()
            }
            Message::Reference(path) => {
                let mut text = self.composer.text();
                while text.ends_with('\n') {
                    text.pop();
                }
                if !text.is_empty() {
                    text.push('\n');
                }
                text.push_str(&localized!("请查看工作目录中的文件：{path}", "Please check this file in the working folder: {path}", "作業フォルダー内の次のファイルを確認してください：{path}", "Проверьте файл в рабочей папке: {path}"));
                self.composer = text_editor::Content::with_text(&text);
                self.composer.perform(text_editor::Action::Move(text_editor::Motion::DocumentEnd));
                operation::focus(Id::new(COMPOSER))
            }
            Message::UseDir => {
                let Some(b) = &self.browse else { return Task::none() };
                let path = b.path.clone();
                self.browse_busy = true;
                self.act("set-workspace", json!({"path": path}))
            }
            Message::ActivityScrolled(v) => {
                let rest = v.content_bounds().height - v.bounds().height - v.absolute_offset().y;
                self.activity_stick = rest <= 8.0;
                Task::none()
            }
            Message::ActivityBottom => {
                self.activity_stick = true;
                operation::snap_to_end(Id::new(ACTIVITY))
            }
            Message::SessionQuery(q) => {
                self.session_query = q;
                Task::none()
            }
            Message::SessionMenu(m) => {
                self.session_menu = m;
                Task::none()
            }
            Message::RefreshSessions => self.load_sessions(),
            Message::ModeMenu(open) => {
                self.mode_menu = open;
                Task::none()
            }
            Message::SetMode(mode) => {
                self.mode_menu = false;
                if self.snap.execution_permission == mode || self.mode_busy {
                    return Task::none();
                }
                self.mode_busy = true;
                self.act("execution-permission", json!({"mode": mode}))
            }
            Message::Find => {
                if self.find.is_some() {
                    self.find = None;
                    return Task::none();
                }
                self.find = Some(String::new());
                operation::focus(Id::new(FIND))
            }
            Message::FindQuery(q) => {
                self.find = Some(q);
                Task::none()
            }
            Message::Export => {
                let Some(c) = self.client.clone() else { return Task::none() };
                Task::perform(blocking(move || export_markdown(&c)), Message::Exported)
            }
            Message::Exported(Ok(path)) => self.notify(localized!("已导出到 {}", "Exported to {}", "{} に書き出しました", "Сохранено в {}", view::short_path(&path))),
            Message::Exported(Err(e)) => self.notify(e),
            Message::Reedit(text) => {
                self.composer = text_editor::Content::with_text(&text);
                self.composer.perform(text_editor::Action::Move(text_editor::Motion::DocumentEnd));
                operation::focus(Id::new(COMPOSER))
            }
            Message::Attach => {
                let have = self.attachments.iter().map(|a| a.1.chars().count()).sum::<usize>();
                let slots = 8usize.saturating_sub(self.attachments.len());
                if slots == 0 {
                    return self.notify(crate::i18n::tr("最多附加 8 个文本文件").into());
                }
                Task::perform(blocking(move || pick_attachments(slots, have)), Message::Attached)
            }
            Message::Attached(Ok(files)) => {
                self.attachments.extend(files);
                Task::none()
            }
            Message::Attached(Err(e)) => {
                if e.is_empty() { Task::none() } else { self.notify(e) }
            }
            Message::RemoveAttachment(i) => {
                if i < self.attachments.len() {
                    self.attachments.remove(i);
                }
                Task::none()
            }
            Message::Retry => match Client::discover() {
                Ok(c) => {
                    self.client = Some(c);
                    self.fatal = None;
                    self.load_sessions()
                }
                Err(e) => {
                    self.fatal = Some(e);
                    Task::none()
                }
            },
        }
    }

    pub fn apply_pal(&mut self, pal: Pal) {
        if pal == self.pal {
            return;
        }
        if pal.motion != self.pal.motion && !self.sidebar.is_animating(Instant::now()) {
            self.sidebar = drawer(self.sidebar.value(), pal.motion);
        }
        if pal.motion != self.pal.motion && !self.inspector.is_animating(Instant::now()) {
            self.inspector = drawer(self.inspector.value(), pal.motion);
            self.mobile_nav = drawer(self.mobile_nav.value(), pal.motion);
        }
        anim::set_motion(pal.motion);
        self.pal = pal;
        self.theme = pal.theme();
        self.viewer.pal = pal;
        self.orbit = view::orbit_svg(&pal);
        self.refresh_aurora();
    }

    fn refresh_aurora(&mut self) {
        let key = format!("{}x{}|{:?}|{}|{}|{:?}", self.win.width.round(), self.win.height.round(), self.pal.grad, self.pal.aurora, self.pal.angle, self.pal.paper);
        if key == self.aurora_key {
            return;
        }
        self.aurora_key = key;
        self.aurora = self
            .pal
            .aurora_svg(self.win.width.round(), self.win.height.round())
            .map(|s| {
                if debug_log() {
                    let _ = std::fs::write("/tmp/xy_aurora.svg", &s);
                }
                svg::Handle::from_memory(s.into_bytes())
            });
    }

    fn browse_to(&mut self, path: String) -> Task<Message> {
        let Some(c) = self.client.clone() else { return Task::none() };
        self.browse_seq += 1;
        let seq = self.browse_seq;
        self.preview = None;
        Task::perform(blocking(move || c.browse(&path)), move |r| Message::Browsed(seq, r))
    }

    fn load_preview_page(&mut self) -> Task<Message> {
        let Some(c) = self.client.clone() else { return Task::none() };
        let Some(pv) = self.preview.as_mut() else { return Task::none() };
        pv.loading = true;
        let (path, page, seq) = (pv.row.clone(), pv.next, pv.seq);
        Task::perform(blocking(move || c.preview(&path, page)), move |r| Message::Previewed(seq, r))
    }

    fn hotkey(&mut self, key: keyboard::Key, m: keyboard::Modifiers) -> Task<Message> {
        use keyboard::Key;
        use keyboard::key::Named;
        if self.modal.is_some() {
            return match key.as_ref() {
                Key::Named(Named::Escape) => self.modal_update(view::modal::Msg::Close),
                Key::Character("k" | "K" | "n" | "N") => Task::none(),
                _ if m.command() => match key.as_ref() {
                    Key::Character("=" | "+") => self.update(Message::ZoomStep(1)),
                    Key::Character("-" | "_") => self.update(Message::ZoomStep(-1)),
                    Key::Character("0") => self.update(Message::ZoomReset),
                    _ => Task::none(),
                },
                _ => Task::none(),
            };
        }
        match key.as_ref() {
            Key::Named(Named::Escape) if self.renaming.is_some() || self.deleting.is_some() => {
                self.update(Message::Dismiss)
            }
            Key::Named(Named::Escape) if self.find.is_some() => {
                self.find = None;
                Task::none()
            }
            Key::Character(c) if m.command() => match c {
                "b" | "B" => self.update(Message::ToggleSidebar),
                "=" | "+" => self.update(Message::ZoomStep(1)),
                "-" | "_" => self.update(Message::ZoomStep(-1)),
                "0" => self.update(Message::ZoomReset),
                "n" | "N" => self.update(Message::NewChat),
                "k" | "K" => self.modal_update(view::modal::Msg::Commands),
                "f" | "F" => self.update(Message::Find),
                _ => Task::none(),
            },
            _ => Task::none(),
        }
    }

    fn send(&mut self) -> Task<Message> {
        let raw = self.composer.text();
        let typed = raw.trim();
        if (typed.is_empty() && self.attachments.is_empty()) || !self.snap.ready || !self.online {
            return Task::none();
        }
        let mut text = typed.to_string();
        if !self.attachments.is_empty() {
            let parts: Vec<String> = self
                .attachments
                .iter()
                .map(|(name, body)| localized!("附加文本：{name}\n\n{body}\n\n—— 文件结束 ——", "Attachment: {name}\n\n{body}\n\n— End of file —", "添付ファイル：{name}\n\n{body}\n\n— ファイル末尾 —", "Вложение: {name}\n\n{body}\n\n— Конец файла —"))
                .collect();
            text.push_str("\n\n");
            text.push_str(&parts.join("\n\n"));
        }
        let body = json!({"text": text});
        self.last_sent = Some(typed.to_string());
        self.attachments.clear();
        self.composer = text_editor::Content::new();
        self.stick = true;
        self.act("send", body)
    }

    fn apply(&mut self, s: Snapshot) -> Task<Message> {
        let was_online = self.online;
        self.online = true;
        self.offline_reason = None;
        if was_online && s.revision == self.snap.revision {
            return Task::none();
        }

        let look = s.appearance.to_string();
        if look != self.look {
            self.look = look;
            // 调色板编辑器开着时以草稿为准，关掉或保存后再同步。
            if !self.palette_editing() {
                self.apply_pal(Pal::from_appearance(&s.appearance));
            }
        }

        // Markdown 增量解析：流式追加只解析新增部分。
        let mut live = HashSet::new();
        for item in s.items.iter().filter(|i| i.kind == "assistant") {
            live.insert(item.id.as_str());
            match self.md.get_mut(&item.id) {
                Some(md) if md.text == item.text => {}
                Some(md) if item.text.starts_with(md.text.as_str()) => {
                    md.content.push_str(&item.text[md.text.len()..]);
                    md.text = item.text.clone();
                }
                _ => {
                    self.md.insert(
                        item.id.clone(),
                        Md { text: item.text.clone(), content: markdown::Content::parse(&item.text) },
                    );
                }
            }
        }
        self.md.retain(|k, _| live.contains(k.as_str()));

        let finished = self.snap.busy && !s.busy;
        let switched = self.snap.session_path != s.session_path;
        let moved = !self.snap.workspace.is_empty() && self.snap.workspace != s.workspace;
        let grew = s.items.iter().filter(|i| i.kind == "tool" || i.kind == "reasoning").count()
            != self.snap.items.iter().filter(|i| i.kind == "tool" || i.kind == "reasoning").count()
            || s.items.last().map(|i| (&i.id, &i.status, i.output.len())) != self.snap.items.last().map(|i| (&i.id, &i.status, i.output.len()));
        self.snap = s;
        if self.snap.permission.is_none() {
            self.root_password.clear();
        }
        let mut tasks = Vec::new();
        if finished || switched {
            tasks.push(self.load_sessions());
        }
        if switched {
            self.shown = PAGE;
            self.stick = true;
            self.open.clear();
        }
        if self.stick {
            tasks.push(operation::snap_to_end(Id::new(TRANSCRIPT)));
        }
        if self.activity_stick && grew {
            tasks.push(operation::snap_to_end(Id::new(ACTIVITY)));
        }
        if moved && self.browse.is_some() {
            self.preview = None;
            tasks.push(self.browse_to(String::new()));
        }
        Task::batch(tasks)
    }
}

fn measure_window() -> Task<Message> {
    window::latest().and_then(window::size).map(Message::Resized)
}

fn export_markdown(c: &Client) -> Result<String, String> {
    let v = c.get("/api/export", 30)?;
    let title = v["title"].as_str().unwrap_or(crate::i18n::tr("对话")).to_string();
    let mut text = format!("# {title}\n\n");
    let rows: Vec<String> = v["messages"]
        .as_array()
        .map(|m| {
            m.iter()
                .map(|r| {
                    let who = if r["role"].as_str() == Some("user") { crate::i18n::tr("你") } else { "OpenMoon" };
                    format!("## {who}\n\n{}", r["content"].as_str().unwrap_or(""))
                })
                .collect()
        })
        .unwrap_or_default();
    text.push_str(&rows.join("\n\n---\n\n"));
    let safe: String = title.chars().map(|ch| if "\\/:*?\"<>|".contains(ch) { '-' } else { ch }).collect();
    let dir = std::env::var_os("XDG_DOWNLOAD_DIR")
        .map(PathBuf::from)
        .filter(|d| d.is_dir())
        .or_else(|| ["Downloads", "下载"].iter().map(|n| api::home().join(n)).find(|d| d.is_dir()))
        .unwrap_or_else(api::home);
    let mut path = dir.join(format!("{safe}.md"));
    let mut n = 2;
    while path.exists() {
        path = dir.join(format!("{safe} ({n}).md"));
        n += 1;
    }
    std::fs::write(&path, text).map_err(|e| localized!("导出失败：{e}", "Export failed: {e}", "書き出しに失敗しました：{e}", "Ошибка экспорта: {e}"))?;
    Ok(path.to_string_lossy().into_owned())
}

/// 和网页版一样的限制：最多 8 个、单个 128 KB、UTF-8 文本、总长 150,000 字符。
fn pick_attachments(slots: usize, have: usize) -> Result<Vec<(String, String)>, String> {
    let out = std::process::Command::new("zenity")
        .args(["--file-selection", "--multiple", "--separator=\n", &format!("--title={}", crate::i18n::tr("附加文本文件"))])
        .output()
        .map_err(|e| localized!("打不开文件选择器：{e}", "Can’t open file picker: {e}", "ファイル選択画面を開けません：{e}", "Не удалось открыть окно выбора файла: {e}"))?;
    if !out.status.success() {
        return Err(String::new());
    }
    let mut files = Vec::new();
    let mut total = have;
    for line in String::from_utf8_lossy(&out.stdout).lines().filter(|l| !l.trim().is_empty()) {
        if files.len() >= slots {
            return Err(crate::i18n::tr("最多附加 8 个文本文件").into());
        }
        let path = PathBuf::from(line);
        let name = path.file_name().map(|n| n.to_string_lossy().into_owned()).unwrap_or_else(|| line.to_string());
        let meta = std::fs::metadata(&path).map_err(|e| format!("{name}：{e}"))?;
        if meta.len() > 128_000 {
            return Err(localized!("{name} 超过 128 KB", "{name} exceeds 128 KB", "{name} は 128 KB を超えています", "Размер файла {name} превышает 128 КБ"));
        }
        let raw = std::fs::read(&path).map_err(|e| format!("{name}：{e}"))?;
        let text = String::from_utf8(raw).map_err(|_| localized!("{name} 不是 UTF-8 文本", "{name} isn’t UTF-8 text", "{name} は UTF-8 のテキストではありません", "Файл {name} не в кодировке UTF-8"))?;
        if text.contains('\0') {
            return Err(localized!("{name} 是二进制文件", "{name} is a binary file", "{name} はバイナリファイルです", "{name} — двоичный файл"));
        }
        total += text.chars().count();
        if total > 150_000 {
            return Err(crate::i18n::tr("附件总长度超过 150,000 字符").into());
        }
        files.push((name, text));
    }
    Ok(files)
}

fn global_event(event: iced::Event, status: event::Status, _id: window::Id) -> Option<Message> {
    if debug_log() {
        if matches!(event, iced::Event::Keyboard(_) | iced::Event::InputMethod(_)) {
            eprintln!("event {event:?} {status:?}");
        }
    }
    match event {
        iced::Event::Window(window::Event::Resized(size)) => Some(Message::Resized(size)),
        iced::Event::Keyboard(keyboard::Event::KeyPressed { key, modifiers, .. })
            if modifiers.command() || matches!(key, keyboard::Key::Named(keyboard::key::Named::Escape)) =>
        {
            Some(Message::Hotkey(key, modifiers))
        }
        _ => None,
    }
}

// ---------- 长轮询 ----------

// Dropping the busy-only subscription closes the receiver and stops the clock.
fn status_clock() -> impl iced::futures::Stream<Item = Message> {
    let (mut tx, rx) = iced::futures::channel::mpsc::channel(1);
    std::thread::spawn(move || loop {
        std::thread::sleep(Duration::from_secs(1));
        if let Err(e) = tx.try_send(Message::StatusSecond) {
            if e.is_disconnected() {
                break;
            }
        }
    });
    rx
}

fn poll(c: &Client) -> impl iced::futures::Stream<Item = Message> + use<> {
    let c = c.clone();
    iced::stream::channel(4, async move |out: Sender<Message>| {
        std::thread::spawn(move || poll_loop(c, out));
        std::future::pending::<()>().await
    })
}

fn poll_loop(c: Client, mut out: Sender<Message>) {
    let mut after = -1i64;
    let mut fails = 0u64;
    loop {
        match c.state(after) {
            Ok(s) => {
                fails = 0;
                after = s.revision;
                if !deliver(&mut out, Message::Snapshot(Box::new(s))) {
                    return;
                }
            }
            Err(e) => {
                fails += 1;
                after = -1;
                if !deliver(&mut out, Message::Offline(e)) {
                    return;
                }
                // 服务重启后端口和 token 会变，换新地址重连。
                if let Ok(fresh) = Client::from_instance_file() {
                    if fresh != c {
                        let _ = deliver(&mut out, Message::Rebind(fresh));
                        return;
                    }
                }
                std::thread::sleep(Duration::from_millis(400 * fails.min(5)));
            }
        }
    }
}

fn deliver(out: &mut Sender<Message>, mut m: Message) -> bool {
    loop {
        match out.try_send(m) {
            Ok(()) => return true,
            Err(e) if e.is_full() => {
                m = e.into_inner();
                std::thread::sleep(Duration::from_millis(12));
            }
            Err(_) => return false,
        }
    }
}

