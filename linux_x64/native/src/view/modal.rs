//! 弹窗：工具 / 技能 / 记忆 / MCP 目录、记忆编辑、设置、命令面板。
//! 对应网页版 workbench.js 的 openModal / openCatalog / editMemory / settings / commandPalette，
//! 尺寸取自 workbench.css 的 dialog / .modal-header / #modal-body / .catalog-row 等规则。
use super::*;
use super::palette::{PMsg, Palette};
use iced::widget::{column, opaque, row, text_editor as te};

pub const SEARCH: &str = "modal-search";
const MEMORY: &str = "memory-content";
const MEMORY_MAX: usize = 2000;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Kind {
    Tools,
    Skills,
    Memory,
    Mcp,
}

impl Kind {
    fn key(self) -> &'static str {
        match self {
            Kind::Tools => "tools",
            Kind::Skills => "skills",
            Kind::Memory => "memory",
            Kind::Mcp => "mcp",
        }
    }
    fn title(self) -> &'static str {
        match self {
            Kind::Tools => crate::i18n::tr("工具"),
            Kind::Skills => crate::i18n::tr("技能"),
            Kind::Memory => crate::i18n::tr("记忆"),
            Kind::Mcp => crate::i18n::tr("MCP 连接"),
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Pane {
    Connection,
    Appearance,
    Language,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Field {
    BaseUrl,
    ApiKey,
    Model,
    Temperature,
    MaxTokens,
    Workspace,
}

pub enum Body {
    Catalog { kind: Kind, rows: Option<Vec<Value>>, error: Option<String>, query: String, open: HashSet<usize> },
    Skill { title: String, md: Option<markdown::Content>, error: Option<String> },
    Memory(Box<MemoryEdit>),
    Settings(Box<Settings>),
    Commands { query: String },
}

pub struct MemoryEdit {
    row: Value,
    content: te::Content,
    tags: String,
    error: Option<String>,
    busy: bool,
    query: String,
}

#[derive(Default)]
pub struct Settings {
    pane: Pane,
    loaded: bool,
    error: Option<String>,
    base_url: String,
    api_key: String,
    model: String,
    temperature: String,
    max_tokens: String,
    workspace: String,
    has_key: bool,
    clear_key: bool,
    models: Vec<String>,
    fetching: bool,
    status: String,
    saving: bool,
    palette: Option<Box<Palette>>,
}

impl Default for Pane {
    fn default() -> Self {
        Pane::Connection
    }
}

pub struct Modal {
    pub body: Body,
    pub anim: Animation<bool>,
}

#[derive(Debug, Clone)]
pub enum Msg {
    Close,
    Catalog(Kind),
    Rows(u64, Result<Value, String>),
    Query(String),
    Toggle(usize),
    Skill(String, String),
    SkillText(u64, Result<Value, String>),
    EditMemory(usize),
    MemoryAction(te::Action),
    MemoryTags(String),
    SaveMemory,
    MemorySaved(u64, Result<Value, String>),
    BackToMemory,
    Settings(Pane),
    SettingsData(u64, Result<Value, String>),
    Pane(Pane),
    Language(&'static str),
    Field(Field, String),
    ClearKey,
    FetchModels,
    Models(u64, Result<Value, String>),
    PickModel(String),
    SaveSettings,
    Saved(u64, Result<Value, String>),
    Palette(PMsg),
    Commands,
    Submit,
    Run(Box<Message>),
}

pub(super) fn m(msg: Msg) -> Message {
    Message::Modal(msg)
}

fn enc(s: &str) -> String {
    s.bytes()
        .map(|b| match b {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_' | b'.' | b'~' => (b as char).to_string(),
            _ => format!("%{b:02X}"),
        })
        .collect()
}

fn num_text(v: &Value) -> String {
    match v {
        Value::Number(n) => n.to_string(),
        Value::String(s) => s.clone(),
        _ => String::new(),
    }
}

fn str_of<'a>(v: &'a Value, k: &str) -> &'a str {
    v[k].as_str().unwrap_or("")
}

fn is_claude(model: &str) -> bool {
    model.to_lowercase().contains("claude")
}

// ---------- 命令面板：网页版 commands 数组 ----------

fn commands() -> Vec<(&'static str, &'static str, &'static str, Message)> {
    vec![
        (crate::i18n::tr("新对话"), "plus", "Ctrl / ⌘ N", Message::NewChat),
        (crate::i18n::tr("查找当前对话"), "search", "", Message::Find),
        (crate::i18n::tr("工作区"), "terminal", "", Message::ToggleInspector),
        (crate::i18n::tr("文件"), "folder", "", Message::FilesTab),
        (crate::i18n::tr("工具"), "tool", "", m(Msg::Catalog(Kind::Tools))),
        (crate::i18n::tr("技能"), "book", "", m(Msg::Catalog(Kind::Skills))),
        (crate::i18n::tr("记忆"), "memory", "", m(Msg::Catalog(Kind::Memory))),
        (crate::i18n::tr("模型与目录"), "sliders", "", m(Msg::Settings(Pane::Connection))),
        (crate::i18n::tr("导出 Markdown"), "download", "", Message::Export),
        (crate::i18n::tr("切换主题"), "sun", "", m(Msg::Settings(Pane::Appearance))),
    ]
}

// ---------- 状态更新 ----------

impl App {
    pub fn modal_animating(&self) -> bool {
        self.modal.as_ref().is_some_and(|md| md.anim.is_animating(self.now))
    }

    fn open_modal(&mut self, body: Body) -> u64 {
        self.modal_seq += 1;
        self.end_palette();
        match &mut self.modal {
            Some(md) => md.body = body,
            None => {
                self.now = Instant::now();
                let ms = (205.0 / self.pal.motion.max(0.25)) as u64;
                let mut anim = Animation::new(false).duration(Duration::from_millis(ms)).easing(Easing::EaseOutCubic);
                anim.go_mut(true, self.now);
                self.modal = Some(Modal { body, anim });
            }
        }
        self.modal_seq
    }

    fn fetch(&self, path: String, done: fn(u64, Result<Value, String>) -> Msg, seq: u64) -> Task<Message> {
        let Some(c) = self.client.clone() else { return Task::none() };
        Task::perform(blocking(move || c.get(&path, 20)), move |r| m(done(seq, r)))
    }

    pub(super) fn post_modal(&self, op: &'static str, body: Value, done: fn(u64, Result<Value, String>) -> Msg, seq: u64) -> Task<Message> {
        let Some(c) = self.client.clone() else { return Task::none() };
        Task::perform(blocking(move || c.post(op, body)), move |r| m(done(seq, r)))
    }

    fn catalog_with(&mut self, kind: Kind, query: String) -> Task<Message> {
        let seq = self.open_modal(Body::Catalog { kind, rows: None, error: None, query, open: HashSet::new() });
        Task::batch([self.fetch(format!("/api/catalog?kind={}", kind.key()), Msg::Rows, seq), operation::focus(Id::new(SEARCH))])
    }

    fn settings_mut(&mut self) -> Option<&mut Settings> {
        match self.modal.as_mut().map(|md| &mut md.body) {
            Some(Body::Settings(s)) => Some(s),
            _ => None,
        }
    }

    pub(super) fn palette_mut(&mut self) -> Option<&mut Palette> {
        self.settings_mut().and_then(|s| s.palette.as_deref_mut())
    }

    /// 调色板编辑器开着（草稿正在预览）时，状态轮询不要覆盖配色。
    pub fn palette_editing(&self) -> bool {
        matches!(self.modal.as_ref().map(|md| &md.body), Some(Body::Settings(s)) if s.palette.is_some())
    }

    /// 切到外观页时按当前外观建一份草稿。
    fn ensure_palette(&mut self) {
        let look = self.snap.appearance.clone();
        if let Some(s) = self.settings_mut() {
            if s.pane == Pane::Appearance && s.palette.is_none() {
                s.palette = Some(Box::new(Palette::new(&look)));
            }
        }
    }

    /// 编辑器结束：没保存的草稿作废，配色回到后端当前值。
    fn end_palette(&mut self) {
        if !self.palette_editing() {
            return;
        }
        if let Some(s) = self.settings_mut() {
            s.palette = None;
        }
        self.look.clear();
        self.apply_pal(Pal::from_appearance(&self.snap.appearance));
    }

    fn settings_body(s: &Settings) -> Value {
        json!({
            "base_url": s.base_url.trim(),
            "api_key": s.api_key,
            "model": s.model.trim(),
            "temperature": s.temperature.trim(),
            "max_tokens": s.max_tokens.trim(),
            "workspace": s.workspace.trim(),
            "clear_key": s.clear_key,
        })
    }

    fn command_matches(&self, query: &str) -> Vec<(&'static str, String, &'static str, Message)> {
        let mut out: Vec<_> = commands()
            .into_iter()
            .filter(|c| c.0.contains(query))
            .map(|(title, icon, key, msg)| (icon, title.to_string(), key, msg))
            .collect();
        if !query.is_empty() {
            for s in self.sessions.iter().filter(|s| s.title.contains(query)) {
                out.push(("chat", s.title.clone(), "", Message::Load(s.path.clone())));
            }
        }
        out
    }

    pub fn modal_update(&mut self, msg: Msg) -> Task<Message> {
        let current = self.modal_seq;
        match msg {
            Msg::Close => {
                self.end_palette();
                self.modal = None;
                self.modal_seq += 1;
                operation::focus(Id::new(COMPOSER))
            }
            Msg::Catalog(kind) => self.catalog_with(kind, String::new()),
            Msg::Rows(seq, r) => {
                if seq == current {
                    if let Some(Modal { body: Body::Catalog { rows, error, .. }, .. }) = &mut self.modal {
                        match r {
                            Ok(v) => *rows = Some(v.as_array().cloned().unwrap_or_default()),
                            Err(e) => *error = Some(e),
                        }
                    }
                }
                Task::none()
            }
            Msg::Query(q) => {
                match self.modal.as_mut().map(|md| &mut md.body) {
                    Some(Body::Catalog { query, .. }) | Some(Body::Commands { query }) => *query = q,
                    _ => {}
                }
                Task::none()
            }
            Msg::Toggle(i) => {
                if let Some(Modal { body: Body::Catalog { open, .. }, .. }) = &mut self.modal {
                    if !open.remove(&i) {
                        open.insert(i);
                    }
                }
                Task::none()
            }
            Msg::Skill(slug, name) => {
                let seq = self.open_modal(Body::Skill { title: name, md: None, error: None });
                self.fetch(format!("/api/skill?slug={}", enc(&slug)), Msg::SkillText, seq)
            }
            Msg::SkillText(seq, r) => {
                if seq == current {
                    if let Some(Modal { body: Body::Skill { md, error, .. }, .. }) = &mut self.modal {
                        match r {
                            Ok(v) => *md = Some(markdown::Content::parse(str_of(&v, "text"))),
                            Err(e) => *error = Some(e),
                        }
                    }
                }
                Task::none()
            }
            Msg::EditMemory(i) => {
                let Some(Modal { body: Body::Catalog { rows: Some(rows), query, .. }, .. }) = &self.modal else { return Task::none() };
                let Some(row) = rows.get(i).cloned() else { return Task::none() };
                let query = query.clone();
                let tags = row["tags"].as_array().map(|t| t.iter().filter_map(Value::as_str).collect::<Vec<_>>().join("，")).unwrap_or_default();
                let content = te::Content::with_text(str_of(&row, "content"));
                self.open_modal(Body::Memory(Box::new(MemoryEdit { row, content, tags, error: None, busy: false, query })));
                operation::focus(Id::new(MEMORY))
            }
            Msg::MemoryAction(a) => {
                if let Some(Modal { body: Body::Memory(e), .. }) = &mut self.modal {
                    let before = e.content.text().chars().count();
                    e.content.perform(a);
                    let text = e.content.text();
                    let after = text.chars().count();
                    if after > MEMORY_MAX && after > before {
                        let cut: String = text.chars().take(MEMORY_MAX).collect();
                        e.content = te::Content::with_text(&cut);
                        e.content.perform(te::Action::Move(te::Motion::DocumentEnd));
                    }
                }
                Task::none()
            }
            Msg::MemoryTags(s) => {
                if let Some(Modal { body: Body::Memory(e), .. }) = &mut self.modal {
                    e.tags = s.chars().take(1600).collect();
                }
                Task::none()
            }
            Msg::SaveMemory => {
                let Some(Modal { body: Body::Memory(e), .. }) = &mut self.modal else { return Task::none() };
                let content = e.content.text().trim_end_matches('\n').to_string();
                if content.trim().is_empty() {
                    e.error = Some(crate::i18n::tr("内容不能为空").into());
                    return Task::none();
                }
                let tags: Vec<String> = e
                    .tags
                    .split([',', '，', '、', '\n'])
                    .map(|t| t.trim().to_string())
                    .filter(|t| !t.is_empty())
                    .collect();
                e.error = None;
                e.busy = true;
                let body = json!({"id": e.row["id"], "revision": e.row["revision"], "content": content, "tags": tags});
                self.post_modal("memory-edit", body, Msg::MemorySaved, current)
            }
            Msg::MemorySaved(seq, r) => {
                if seq != current {
                    return match r {
                        Ok(_) => self.flash(crate::i18n::tr("记忆已更新").into(), 2200),
                        Err(e) => self.notify(e),
                    };
                }
                let Some(Modal { body: Body::Memory(e), .. }) = &mut self.modal else { return Task::none() };
                match r {
                    Ok(_) => {
                        let query = std::mem::take(&mut e.query);
                        let back = self.catalog_with(Kind::Memory, query);
                        Task::batch([back, self.flash(crate::i18n::tr("记忆已更新").into(), 2200)])
                    }
                    Err(err) => {
                        e.busy = false;
                        e.error = Some(err);
                        Task::none()
                    }
                }
            }
            Msg::BackToMemory => {
                let query = match &self.modal {
                    Some(Modal { body: Body::Memory(e), .. }) => e.query.clone(),
                    _ => String::new(),
                };
                self.catalog_with(Kind::Memory, query)
            }
            Msg::Settings(pane) => {
                let seq = self.open_modal(Body::Settings(Box::new(Settings { pane, ..Default::default() })));
                self.ensure_palette();
                self.fetch("/api/catalog?kind=settings".into(), Msg::SettingsData, seq)
            }
            Msg::SettingsData(seq, r) => {
                if seq != current {
                    return Task::none();
                }
                if let Some(s) = self.settings_mut() {
                    match r {
                        Ok(v) => {
                            s.base_url = str_of(&v, "base_url").to_string();
                            s.model = str_of(&v, "model").to_string();
                            s.workspace = str_of(&v, "workspace").to_string();
                            s.temperature = num_text(&v["temperature"]);
                            s.max_tokens = num_text(&v["max_tokens"]);
                            s.has_key = v["has_key"].as_bool().unwrap_or(false);
                            s.loaded = true;
                        }
                        Err(e) => s.error = Some(e),
                    }
                }
                Task::none()
            }
            Msg::Language(code) => {
                crate::i18n::select(code);
                self.save_prefs();
                Task::none()
            }
            Msg::Pane(p) => {
                if let Some(s) = self.settings_mut() {
                    s.pane = p;
                }
                self.ensure_palette();
                Task::none()
            }
            Msg::Field(f, v) => {
                if let Some(s) = self.settings_mut() {
                    match f {
                        Field::BaseUrl => s.base_url = v,
                        Field::ApiKey => s.api_key = v,
                        Field::Model => s.model = v,
                        Field::Temperature => {
                            if v.chars().all(|c| c.is_ascii_digit() || c == '.') {
                                s.temperature = v
                            }
                        }
                        Field::MaxTokens => {
                            if v.chars().all(|c| c.is_ascii_digit()) {
                                s.max_tokens = v
                            }
                        }
                        Field::Workspace => s.workspace = v,
                    }
                }
                Task::none()
            }
            Msg::ClearKey => {
                if let Some(s) = self.settings_mut() {
                    s.clear_key = !s.clear_key;
                }
                Task::none()
            }
            Msg::FetchModels => {
                let Some(s) = self.settings_mut() else { return Task::none() };
                s.fetching = true;
                s.status.clear();
                let body = Self::settings_body(s);
                self.post_modal("models", body, Msg::Models, current)
            }
            Msg::Models(seq, r) => {
                if seq != current {
                    return Task::none();
                }
                if let Some(s) = self.settings_mut() {
                    s.fetching = false;
                    match r {
                        Ok(v) => {
                            s.models = v["models"].as_array().map(|a| a.iter().filter_map(Value::as_str).map(String::from).collect()).unwrap_or_default();
                            s.status = localized!("已拉取 {} 个模型", "Models loaded: {}", "モデルを {} 件取得しました", "Загружено моделей: {}", s.models.len());
                        }
                        Err(e) => s.status = e,
                    }
                }
                Task::none()
            }
            Msg::PickModel(model) => {
                if let Some(s) = self.settings_mut() {
                    s.model = model;
                }
                Task::none()
            }
            Msg::SaveSettings => {
                if self.snap.busy {
                    return self.notify(crate::i18n::tr("先停止当前任务再切换模型").into());
                }
                let Some(s) = self.settings_mut() else { return Task::none() };
                if !s.loaded || s.saving {
                    return Task::none();
                }
                s.saving = true;
                let body = Self::settings_body(s);
                self.post_modal("settings", body, Msg::Saved, current)
            }
            Msg::Saved(seq, r) => {
                if seq == current {
                    if let Some(s) = self.settings_mut() {
                        s.saving = false;
                        if r.is_ok() {
                            s.api_key.clear();
                            s.clear_key = false;
                        }
                    }
                }
                match r {
                    Ok(_) => {
                        let mut tasks = vec![self.flash(crate::i18n::tr("连接已保存，模型已切换").into(), 2600)];
                        self.browse = None;
                        if self.inspector.value() && self.tab == Tab::Files {
                            tasks.push(self.browse_to(String::new()));
                        }
                        Task::batch(tasks)
                    }
                    Err(e) => self.notify(e),
                }
            }
            Msg::Palette(pm) => self.palette_update(pm),
            Msg::Commands => {
                self.open_modal(Body::Commands { query: String::new() });
                operation::focus(Id::new(SEARCH))
            }
            Msg::Submit => {
                let Some(Modal { body: Body::Commands { query }, .. }) = &self.modal else { return Task::none() };
                match self.command_matches(&query.clone()).into_iter().next() {
                    Some((_, _, _, msg)) => self.modal_update(Msg::Run(Box::new(msg))),
                    None => Task::none(),
                }
            }
            Msg::Run(msg) => {
                self.modal = None;
                self.modal_seq += 1;
                self.update(*msg)
            }
        }
    }

    // ---------- 视图 ----------

    pub fn modal_view(&self) -> Option<El<'_>> {
        let md = self.modal.as_ref()?;
        let p = self.pal;
        let k = md.anim.interpolate(0.0, 1.0, self.now);
        let title: String = match &md.body {
            Body::Catalog { kind, .. } => kind.title().to_string(),
            Body::Skill { title, .. } => title.clone(),
            Body::Memory(_) => crate::i18n::tr("编辑记忆").into(),
            Body::Settings(_) => crate::i18n::tr("设置").into(),
            Body::Commands { .. } => crate::i18n::tr("搜索与命令").into(),
        };
        let header = container(
            row![
                t(title, 19.0, 26.6).font(MEDIUM).color(p.ink),
                space::horizontal(),
                icon_button(p, "close", 17.0, 34.0, Some(m(Msg::Close))),
            ]
            .align_y(Alignment::Center),
        )
        .padding(pad(25.0, 28.0, 21.0, 28.0));
        let body = match &md.body {
            Body::Catalog { kind, rows, error, query, open } => self.catalog_body(*kind, rows.as_deref(), error.as_deref(), query, open),
            Body::Skill { md, error, .. } => self.skill_body(md.as_ref(), error.as_deref()),
            Body::Memory(e) => self.memory_body(e),
            Body::Settings(s) => self.settings_view(s),
            Body::Commands { query } => self.commands_body(query),
        };
        let max_body = (self.win.height * 0.83 - 103.0).max(140.0);
        let scroll = scrollable(container(body).padding(pad(22.0, 28.0, 28.0, 28.0)).width(Fill))
            .direction(scrollable::Direction::Vertical(scrollable::Scrollbar::new().width(4).scroller_width(4)))
            .style(thin_scroll(p));
        let dialog = container(column![header, hline(p.line), container(scroll).max_height(max_body)])
            .width(Fill)
            .max_width(650)
            .style(move |_| container::Style {
                background: Some(p.paper.into()),
                text_color: Some(p.ink),
                border: Border { color: p.line, width: 1.0, radius: 13.0.into() },
                shadow: Shadow { color: alpha(p.shadow_color, 0.55 * k), offset: Vector::new(0.0, 20.0), blur_radius: 90.0 },
                ..Default::default()
            });
        // 网页版 moon-surface：205ms 从下方 8px 浮上来；遮罩 170ms 淡入。
        let rise = 8.0 * (1.0 - k);
        Some(
            opaque(
                container(dialog)
                    .center(Fill)
                    .padding(pad(16.0 + rise, 16.0, (16.0 - rise).max(0.0), 16.0))
                    .style(bg(alpha(p.shadow_color, 0.5 * k.min(1.0)))),
            )
            .into(),
        )
    }

    fn search_box<'a>(&self, placeholder: String, value: &'a str, submit: bool) -> El<'a> {
        let p = self.pal;
        let mut input = text_input(&placeholder, value)
            .id(Id::new(SEARCH))
            .on_input(|s| m(Msg::Query(s)))
            .size(12)
            .line_height(LineHeight::Absolute(19.2.into()))
            .padding(0)
            .font(UI)
            .style(plain_input(p));
        if submit {
            input = input.on_submit(m(Msg::Submit));
        }
        container(row![ico("search", p.muted, 16.0), input].spacing(10).align_y(Alignment::Center))
            .padding([9, 12])
            .width(Fill)
            .style(boxed(Some(p.surface), Some(p.line), 6.0))
            .into()
    }

    fn catalog_body<'a>(&'a self, kind: Kind, rows: Option<&'a [Value]>, error: Option<&'a str>, query: &'a str, open: &'a HashSet<usize>) -> El<'a> {
        let p = self.pal;
        let mut col = Column::new().push(self.search_box(localized!("搜索{}…", "Search: {}…", "{}を検索…", "Поиск: {}…", kind.title()), query, false)).push(gap(20.0));
        let Some(rows) = rows else {
            return col.push(empty(p, error.unwrap_or(crate::i18n::tr("读取中…")), error.is_some())).into();
        };
        let q = query.to_lowercase();
        let mut any = false;
        for (i, row) in rows.iter().enumerate() {
            if !q.is_empty() && !row.to_string().to_lowercase().contains(&q) {
                continue;
            }
            any = true;
            col = col.push(if kind == Kind::Memory { self.memory_row(i, row) } else { self.catalog_row(kind, i, row, open.contains(&i)) });
        }
        if !any {
            col = col.push(empty(p, crate::i18n::tr("没有匹配的记录"), false));
        }
        col.into()
    }

    fn memory_row<'a>(&'a self, i: usize, row: &'a Value) -> El<'a> {
        let p = self.pal;
        let mut col = Column::new().push(t(str_of(row, "content"), 12.0, 22.2).color(p.ink).width(Fill)).push(gap(9.0));
        let tags: Vec<El<'a>> = row["tags"]
            .as_array()
            .into_iter()
            .flatten()
            .filter_map(Value::as_str)
            .map(|tag| container(t(tag, 9.0, 14.4).color(p.accent)).padding([2, 7]).style(boxed(Some(p.accent_soft), None, 4.0)).into())
            .collect();
        if !tags.is_empty() {
            col = col.push(iced::widget::Row::with_children(tags).spacing(6).wrap().vertical_spacing(6)).push(gap(9.0));
        }
        let stamp = [str_of(row, "recorded"), str_of(row, "created")].into_iter().find(|s| !s.is_empty()).unwrap_or(crate::i18n::tr("时间未知"));
        let kind = str_of(row, "kind");
        let importance = row["importance"].as_i64().unwrap_or(3);
        col = col.push(
            row![
                t(stamp, 10.0, 16.0).font(MONO).color(p.muted),
                t(localized!("{} · 重要度 {importance}", "{} · Priority: {importance}", "{} · 重要度 {importance}", "{} · Важность: {importance}", if kind.is_empty() { "fact" } else { kind }), 9.0, 14.4).color(p.muted),
                text_button(p, crate::i18n::tr("编辑"), Some(m(Msg::EditMemory(i)))),
            ]
            .spacing(10)
            .align_y(Alignment::Center),
        );
        column![container(col).padding([16, 0]), hline(p.line)].into()
    }

    fn catalog_row<'a>(&'a self, kind: Kind, i: usize, row: &'a Value, open: bool) -> El<'a> {
        let p = self.pal;
        let name = [str_of(row, "name"), str_of(row, "slug")].into_iter().find(|s| !s.is_empty()).unwrap_or("");
        let tag = match kind {
            Kind::Tools => (if row["dangerous"].as_bool().unwrap_or(false) { crate::i18n::tr("需确认") } else { crate::i18n::tr("可调用") }).to_string(),
            Kind::Skills => format!("{:.1} KB", row["size"].as_f64().unwrap_or(0.0) / 1024.0),
            _ => str_of(row, "transport").to_string(),
        };
        let summary = button(
            row![
                t(name, 11.0, 17.6).font(MONO).width(Fill),
                t(tag, 9.0, 14.4).color(p.muted),
                ico_w(if open { "chev-up" } else { "chev-down" }, p.muted, 12.0, 1.8),
            ]
            .spacing(10)
            .align_y(Alignment::Center),
        )
        .padding(0)
        .width(Fill)
        .style(bstyle(p, None, None, p.ink, p.accent, None, 0.0))
        .on_press(m(Msg::Toggle(i)));
        let mut col = Column::new().push(summary);
        if open {
            col = col.push(gap(12.0));
            match kind {
                Kind::Tools => {
                    let params = serde_json::to_string_pretty(&row["parameters"]).unwrap_or_default();
                    col = col
                        .push(t(str_of(row, "description"), 12.0, 21.6).color(p.muted))
                        .push(gap(12.0))
                        .push(code_box(p, params, (self.win.height * 0.45).max(120.0)));
                }
                Kind::Skills => {
                    col = col
                        .push(t(str_of(row, "summary"), 12.0, 21.6).color(p.muted))
                        .push(gap(8.0))
                        .push(text_button(p, crate::i18n::tr("阅读技能 ↗"), Some(m(Msg::Skill(str_of(row, "slug").to_string(), name.to_string())))));
                }
                _ => {
                    let status = match str_of(row, "status") {
                        "connected" => crate::i18n::tr("已连接"),
                        "disabled" => crate::i18n::tr("已停用"),
                        "error" => crate::i18n::tr("连接失败"),
                        "connecting" => crate::i18n::tr("连接中"),
                        _ => crate::i18n::tr("未连接"),
                    };
                    col = col.push(t(localized!("{status} · {} 个工具", "{status} · Tools: {}", "{status} · ツール {} 件", "{status} · Инструментов: {}", row["tools"].as_i64().unwrap_or(0)), 12.0, 21.6).color(p.muted));
                }
            }
        }
        column![container(col).padding([13, 0]), hline(p.line)].into()
    }

    fn skill_body<'a>(&'a self, md: Option<&'a markdown::Content>, error: Option<&'a str>) -> El<'a> {
        let p = self.pal;
        match md {
            Some(md) => markdown::view_with(md.items(), md_settings(p), &self.viewer),
            None => empty(p, error.unwrap_or(crate::i18n::tr("读取中…")), error.is_some()),
        }
    }

    fn memory_body<'a>(&'a self, e: &'a MemoryEdit) -> El<'a> {
        let p = self.pal;
        let count = e.content.text().trim_end_matches('\n').chars().count();
        let editor = container(
            text_editor(&e.content)
                .id(Id::new(MEMORY))
                .on_action(|a| m(Msg::MemoryAction(a)))
                .size(12)
                .line_height(LineHeight::Absolute(21.6.into()))
                .font(UI)
                .height(Length::Fixed(8.0 * 21.6 + 20.0))
                .padding([10, 12])
                .style(editor_style(p)),
        )
        .style(boxed(Some(p.surface), Some(p.line), 5.0));
        let tags = text_input(crate::i18n::tr("多个标签用逗号分隔"), &e.tags)
            .on_input(|s| m(Msg::MemoryTags(s)))
            .on_submit(m(Msg::SaveMemory))
            .size(12)
            .padding([10, 12])
            .font(MONO)
            .style(field_input(p));
        let mut col = column![
            t(crate::i18n::tr("内容"), 11.0, 17.6).color(p.ink),
            gap(7.0),
            editor,
            gap(6.0),
            row![space::horizontal(), t(format!("{count} / {MEMORY_MAX}"), 10.0, 16.0).font(MONO).color(p.muted)],
            gap(14.0),
            t(crate::i18n::tr("标签"), 11.0, 17.6).color(p.ink),
            gap(7.0),
            tags,
        ];
        if let Some(err) = &e.error {
            col = col.push(gap(12.0)).push(t(err.as_str(), 11.0, 17.6).color(p.error));
        }
        let idle = !e.busy;
        col.push(gap(24.0))
            .push(
                row![
                    space::horizontal(),
                    secondary(p, crate::i18n::tr("取消"), idle.then(|| m(Msg::BackToMemory))),
                    primary(p, if e.busy { crate::i18n::tr("保存中…") } else { crate::i18n::tr("保存修改") }, (idle && count > 0).then(|| m(Msg::SaveMemory))),
                ]
                .spacing(10),
            )
            .into()
    }

    fn settings_view<'a>(&'a self, s: &'a Settings) -> El<'a> {
        let p = self.pal;
        let tab = |pane: Pane, label: &'static str| -> El<'a> {
            let active = s.pane == pane;
            button(t(label, 12.0, 19.2))
                .padding([7, 16])
                .style(if active {
                    bstyle(p, Some(p.accent_soft), Some(p.accent_soft), p.accent, p.accent, None, 6.0)
                } else {
                    bstyle(p, None, Some(p.hover), p.ink, p.ink, None, 6.0)
                })
                .on_press(m(Msg::Pane(pane)))
                .into()
        };
        let tabs = column![
            row![tab(Pane::Connection, crate::i18n::tr("模型与连接")), tab(Pane::Appearance, crate::i18n::tr("外观与调色板")), tab(Pane::Language, crate::i18n::tr("语言"))].spacing(8),
            gap(13.0),
            hline(p.line),
            gap(22.0),
        ];
        let pane = match s.pane {
            Pane::Connection => self.connection_pane(s),
            Pane::Appearance => self.appearance_pane(s),
            Pane::Language => {
                let mut choices = Column::new().spacing(8)
                    .push(t(crate::i18n::tr("界面语言"), 12.0, 19.2).color(p.muted));
                for (code, name) in crate::i18n::LANGUAGES {
                    let active = crate::i18n::language() == code;
                    choices = choices.push(button(t(name, 13.0, 21.0))
                        .width(Fill).padding([10, 14])
                        .style(if active {
                            bstyle(p, Some(p.accent_soft), Some(p.accent_soft), p.accent, p.accent, None, 6.0)
                        } else {
                            bstyle(p, None, Some(p.hover), p.ink, p.ink, None, 6.0)
                        }).on_press(m(Msg::Language(code))));
                }
                choices.into()
            },
        };
        column![tabs, pane].into()
    }

    fn connection_pane<'a>(&'a self, s: &'a Settings) -> El<'a> {
        let p = self.pal;
        if !s.loaded {
            return empty(p, s.error.as_deref().unwrap_or(crate::i18n::tr("读取中…")), s.error.is_some());
        }
        let input = |placeholder: &str, value: &'a str, f: Field| {
            text_input(placeholder, value)
                .on_input(move |v| m(Msg::Field(f, v)))
                .on_submit(m(Msg::SaveSettings))
                .size(12)
                .padding([10, 12])
                .font(MONO)
                .style(field_input(p))
        };
        let field = |label: &'static str, body: El<'a>| -> El<'a> { column![t(label, 11.0, 17.6).color(p.ink), gap(7.0), body].width(Fill).into() };

        let key_hint = if s.has_key { crate::i18n::tr("已配置 · 留空保留原 Key") } else { crate::i18n::tr("输入 Key（仅保存在本机）") };
        let check = container(if s.clear_key { ico_w("check", p.button_text, 10.0, 2.2) } else { Space::new().into() })
            .center(13)
            .style(boxed(Some(if s.clear_key { p.accent } else { p.surface }), Some(if s.clear_key { p.accent } else { p.line }), 3.0));
        let clear = button(row![check, t(crate::i18n::tr("无 Key / 清除已保存 Key"), 11.0, 17.6).color(p.muted)].spacing(8).align_y(Alignment::Center))
            .padding([2, 0])
            .style(bstyle(p, None, None, p.muted, p.ink, None, 0.0))
            .on_press(m(Msg::ClearKey));
        let key = column![input(key_hint, &s.api_key, Field::ApiKey).secure(true), gap(8.0), clear];

        let fetch = secondary(p, if s.fetching { crate::i18n::tr("拉取中…") } else { crate::i18n::tr("拉取模型") }, (!s.fetching).then(|| m(Msg::FetchModels)));
        let mut model = column![row![input(crate::i18n::tr("模型 ID"), &s.model, Field::Model).width(Fill), fetch].spacing(9).align_y(Alignment::Center)];
        if !s.models.is_empty() {
            let chips: Vec<El<'a>> = s
                .models
                .iter()
                .map(|name| {
                    let on = *name == s.model;
                    button(t(name.as_str(), 11.0, 17.6).font(MONO))
                        .padding([5, 10])
                        .style(bstyle(p, Some(if on { p.accent_soft } else { p.surface }), Some(p.hover), if on { p.accent } else { p.ink }, p.ink, Some(if on { p.accent } else { p.line }), 5.0))
                        .on_press(m(Msg::PickModel(name.clone())))
                        .into()
                })
                .collect();
            let list = scrollable(iced::widget::Row::with_children(chips).spacing(6).wrap().vertical_spacing(6))
                .direction(scrollable::Direction::Vertical(scrollable::Scrollbar::new().width(3).scroller_width(3)))
                .style(thin_scroll(p));
            model = model.push(gap(9.0)).push(container(list).max_height(150));
        }

        let temperature: El<'a> = if is_claude(&s.model) {
            text_input("", crate::i18n::tr("自动（Claude）")).size(12).padding([10, 12]).font(MONO).style(field_input(p)).into()
        } else {
            input("0.7", &s.temperature, Field::Temperature).into()
        };
        let grid = column![
            field(crate::i18n::tr("API Base URL"), input("https://api.example.com/v1", &s.base_url, Field::BaseUrl).into()),
            field(crate::i18n::tr("API Key"), key.into()),
            field(crate::i18n::tr("模型 ID"), model.into()),
            row![field(crate::i18n::tr("温度（0–2）"), temperature), field(crate::i18n::tr("输出上限"), input("4096", &s.max_tokens, Field::MaxTokens).into())].spacing(18),
            field(crate::i18n::tr("工作目录"), input("~/project", &s.workspace, Field::Workspace).into()),
            container(t(s.status.as_str(), 11.0, 17.6).color(p.muted)).height(Length::Fixed(18.0)),
        ]
        .spacing(21);
        let busy = self.snap.busy || s.saving;
        column![
            grid,
            gap(20.0),
            t(crate::i18n::tr("兼容 OpenAI 接口。模型连接与 Key 保存到本机私有配置；工作目录仅本次生效。"), 10.0, 16.0).color(p.muted),
            gap(4.0),
            row![
                space::horizontal(),
                secondary(p, crate::i18n::tr("MCP 连接"), Some(m(Msg::Catalog(Kind::Mcp)))),
                primary(p, if s.saving { crate::i18n::tr("保存中…") } else { crate::i18n::tr("保存并切换") }, (!busy).then(|| m(Msg::SaveSettings))),
            ]
            .spacing(10),
        ]
        .into()
    }

    fn appearance_pane<'a>(&'a self, s: &'a Settings) -> El<'a> {
        match s.palette.as_deref() {
            Some(pl) => self.palette_pane(pl),
            None => empty(self.pal, crate::i18n::tr("读取中…"), false),
        }
    }

    fn commands_body<'a>(&'a self, query: &'a str) -> El<'a> {
        let p = self.pal;
        let mut col = Column::new().push(self.search_box(crate::i18n::tr("输入命令或会话名称…").into(), query, true)).push(gap(20.0));
        let rows = self.command_matches(query);
        if rows.is_empty() {
            return col.push(empty(p, crate::i18n::tr("没有匹配的结果"), false)).into();
        }
        for (icon, title, key, msg) in rows {
            col = col.push(
                button(
                    row![ico(icon, p.muted, 17.0), t(title, 12.0, 19.2), space::horizontal(), t(key, 10.0, 16.0).font(MONO).color(p.muted)]
                        .spacing(12)
                        .align_y(Alignment::Center),
                )
                .padding([11, 12])
                .width(Fill)
                .style(ghost(p, p.ink, 5.0))
                .on_press(m(Msg::Run(Box::new(msg)))),
            );
        }
        col.into()
    }
}

fn empty<'a>(p: Pal, s: &str, error: bool) -> El<'a> {
    container(t(s.to_string(), 12.0, 19.2).color(if error { p.error } else { p.muted })).padding([24, 0]).into()
}

fn code_box<'a>(p: Pal, s: String, max_h: f32) -> El<'a> {
    let inner = scrollable(container(t(s, 11.0, 20.9).font(MONO).color(p.ink)).padding(14).width(Fill))
        .direction(scrollable::Direction::Vertical(scrollable::Scrollbar::new().width(3).scroller_width(3)))
        .style(thin_scroll(p));
    container(inner).max_height(max_h).style(boxed(Some(p.code), None, 5.0)).into()
}

pub(super) fn text_button<'a>(p: Pal, label: &'a str, msg: Option<Message>) -> El<'a> {
    button(t(label, 11.0, 17.6)).padding([4, 6]).style(bstyle(p, None, Some(p.hover), p.accent, p.accent, None, 4.0)).on_press_maybe(msg).into()
}

pub(super) fn primary<'a>(p: Pal, label: &'a str, msg: Option<Message>) -> El<'a> {
    button(t(label, 12.0, 19.2))
        .padding([9, 18])
        .style(bstyle(p, Some(p.accent), Some(brighten(p.accent, 1.15)), p.button_text, p.button_text, None, 6.0))
        .on_press_maybe(msg)
        .into()
}

pub(super) fn secondary<'a>(p: Pal, label: &'a str, msg: Option<Message>) -> El<'a> {
    button(t(label, 12.0, 19.2))
        .padding([9, 18])
        .style(bstyle(p, Some(p.surface), Some(p.hover), p.ink, p.ink, Some(p.line), 6.0))
        .on_press_maybe(msg)
        .into()
}
