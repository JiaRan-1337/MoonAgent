//! 本机工作台服务的 HTTP 协议：GET /api/state 长轮询快照，POST /api/<op> 发动作。
use serde::{Deserialize, Deserializer};
use serde_json::Value;
use std::path::PathBuf;
use std::time::Duration;

#[derive(Debug, Clone, Hash, PartialEq, Eq)]
pub struct Client {
    pub base: String,
    pub token: String,
}

impl Client {
    pub fn from_url(url: &str) -> Option<Self> {
        let (base, token) = url.trim().split_once("/#")?;
        if !base.starts_with("http://127.0.0.1:") || token.is_empty() {
            return None;
        }
        Some(Self { base: base.to_string(), token: token.to_string() })
    }

    /// 优先用启动参数；没有就读运行中服务写下的 instance.json。
    pub fn discover() -> Result<Self, String> {
        if let Some(arg) = std::env::args().nth(1) {
            return Self::from_url(&arg).ok_or_else(|| crate::i18n::tr("启动参数不是有效的工作台地址").to_string());
        }
        Self::from_instance_file()
    }

    pub fn from_instance_file() -> Result<Self, String> {
        let raw = std::fs::read_to_string(runtime_dir().join("instance.json"))
            .map_err(|e| localized!("没找到运行中的OpenMoon服务（{e}）。先用桌面入口启动一次。", "OpenMoon isn’t running ({e}). Start it from the desktop first.", "OpenMoon が起動していません（{e}）。デスクトップから起動してください。", "Служба OpenMoon не найдена ({e}). Запустите приложение с рабочего стола."))?;
        let v: Value = serde_json::from_str(&raw).map_err(|e| localized!("instance.json 损坏：{e}", "Invalid instance.json: {e}", "instance.json を読み取れません：{e}", "Ошибка чтения instance.json: {e}"))?;
        Self::from_url(v["url"].as_str().unwrap_or("")).ok_or_else(|| crate::i18n::tr("instance.json 里的地址无效").to_string())
    }

    fn agent(read_timeout: u64) -> ureq::Agent {
        // 回环地址，不走任何代理。
        ureq::AgentBuilder::new()
            .timeout_connect(Duration::from_secs(3))
            .timeout_read(Duration::from_secs(read_timeout))
            .build()
    }

    fn auth(&self) -> String {
        format!("Bearer {}", self.token)
    }

    pub fn get(&self, path: &str, read_timeout: u64) -> Result<Value, String> {
        read(Self::agent(read_timeout).get(&format!("{}{}", self.base, path)).set("Authorization", &self.auth()).call())
    }

    pub fn state(&self, after: i64) -> Result<Snapshot, String> {
        let resp = Self::agent(40)
            .get(&format!("{}/api/state?after={after}", self.base))
            .set("Authorization", &self.auth())
            .call();
        match resp {
            Ok(r) => serde_json::from_reader(r.into_reader()).map_err(|e| localized!("状态解析失败：{e}", "Can’t read workspace state: {e}", "状態を読み取れません：{e}", "Не удалось прочитать состояние: {e}")),
            Err(e) => Err(describe(e)),
        }
    }

    pub fn post(&self, op: &str, body: Value) -> Result<Value, String> {
        read(Self::agent(90)
            .post(&format!("{}/api/{op}", self.base))
            .set("Authorization", &self.auth())
            .set("Content-Type", "application/json")
            .send_string(&body.to_string()))
    }

    pub fn browse(&self, path: &str) -> Result<Value, String> {
        read(Self::agent(15)
            .get(&format!("{}/api/browse", self.base))
            .set("Authorization", &self.auth())
            .query("path", path)
            .call())
    }

    pub fn preview(&self, path: &str, page: i64) -> Result<Value, String> {
        read(Self::agent(20)
            .get(&format!("{}/api/files", self.base))
            .set("Authorization", &self.auth())
            .query("preview", "1")
            .query("page", &page.to_string())
            .query("path", path)
            .call())
    }

    pub fn sessions(&self) -> Result<Vec<Session>, String> {
        let v = self.get("/api/sessions", 15)?;
        Ok(v.as_array()
            .map(|rows| rows.iter().filter_map(Session::from_value).collect())
            .unwrap_or_default())
    }
}

pub fn runtime_dir() -> PathBuf {
    std::env::var_os("XDG_RUNTIME_DIR")
        .map(PathBuf::from)
        .unwrap_or_else(|| home().join(".cache"))
        .join("openmoon-workbench")
}

pub fn home() -> PathBuf {
    std::env::var_os("HOME").map(PathBuf::from).unwrap_or_else(|| PathBuf::from("/tmp"))
}

fn read(resp: Result<ureq::Response, ureq::Error>) -> Result<Value, String> {
    match resp {
        Ok(r) => serde_json::from_reader(r.into_reader()).map_err(|e| localized!("响应解析失败：{e}", "Can’t read response: {e}", "応答を読み取れません：{e}", "Не удалось прочитать ответ: {e}")),
        Err(e) => Err(describe(e)),
    }
}

fn describe(e: ureq::Error) -> String {
    match e {
        ureq::Error::Status(code, r) => serde_json::from_reader::<_, Value>(r.into_reader())
            .ok()
            .and_then(|v| v["error"].as_str().map(|s| crate::i18n::tr(s).to_owned()))
            .unwrap_or_else(|| localized!("服务返回 HTTP {code}", "Service returned HTTP {code}", "サービスから HTTP {code} が返されました", "Ответ службы: HTTP {code}")),
        ureq::Error::Transport(t) => localized!("连不上本机服务：{t}", "Local service unavailable: {t}", "ローカルサービスに接続できません：{t}", "Нет связи с локальной службой: {t}"),
    }
}

/// 后端偶尔给 null，统一当默认值处理。
fn lenient<'de, D: Deserializer<'de>, T: Default + Deserialize<'de>>(d: D) -> Result<T, D::Error> {
    Ok(Option::<T>::deserialize(d)?.unwrap_or_default())
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct Snapshot {
    #[serde(default, deserialize_with = "lenient")]
    pub revision: i64,
    #[serde(default, deserialize_with = "lenient")]
    pub ready: bool,
    #[serde(default)]
    pub error: Option<String>,
    #[serde(default, deserialize_with = "lenient")]
    pub busy: bool,
    #[serde(default, deserialize_with = "lenient")]
    pub title: String,
    #[serde(default, deserialize_with = "lenient")]
    pub items: Vec<Item>,
    #[serde(default)]
    pub session_path: Option<String>,
    #[serde(default, deserialize_with = "lenient")]
    pub model: String,
    #[serde(default, deserialize_with = "lenient")]
    pub workspace: String,
    #[serde(default, deserialize_with = "lenient")]
    pub pending: i64,
    #[serde(default)]
    pub permission: Option<Permission>,
    #[serde(default)]
    pub appearance: Value,
    #[serde(default, deserialize_with = "lenient")]
    pub demo: bool,
    #[serde(default, deserialize_with = "lenient")]
    pub execution_permission: String,
    #[serde(default, deserialize_with = "lenient")]
    pub started: f64,
    #[serde(default)]
    pub stats: Value,
}

#[derive(Debug, Clone, Deserialize)]
pub struct Item {
    pub id: String,
    pub kind: String,
    #[serde(default, deserialize_with = "lenient")]
    pub time: f64,
    #[serde(default, deserialize_with = "lenient")]
    pub text: String,
    #[serde(default, deserialize_with = "lenient")]
    pub name: String,
    #[serde(default)]
    pub arguments: Value,
    #[serde(default, deserialize_with = "lenient")]
    pub status: String,
    #[serde(default, deserialize_with = "lenient")]
    pub output: String,
    #[serde(default, deserialize_with = "lenient")]
    pub level: String,
    #[allow(dead_code)]
    #[serde(default, deserialize_with = "lenient")]
    pub streaming: bool,
    #[serde(default, deserialize_with = "lenient")]
    pub interjection: bool,
    #[serde(default)]
    pub elapsed: Option<f64>,
    #[serde(default, deserialize_with = "lenient")]
    pub truncated: bool,
}

#[derive(Debug, Clone, Deserialize)]
pub struct Permission {
    pub id: String,
    #[serde(default, deserialize_with = "lenient")]
    pub action: String,
    #[serde(default)]
    pub detail: Value,
    #[serde(default, deserialize_with = "lenient")]
    pub root: bool,
}

#[derive(Debug, Clone)]
pub struct Session {
    pub path: String,
    pub title: String,
    pub turns: i64,
    pub saved_at: f64,
}

impl Session {
    fn from_value(v: &Value) -> Option<Self> {
        Some(Self {
            path: v["path"].as_str()?.to_string(),
            title: v["title"].as_str().filter(|t| !t.trim().is_empty()).unwrap_or(crate::i18n::tr("未命名对话")).to_string(),
            turns: v["turns"].as_i64().unwrap_or(0),
            saved_at: v["saved_at"].as_f64().unwrap_or(0.0),
        })
    }
}

/// 工具参数既可能是 JSON 字符串也可能是对象，统一转成可读文本。
pub fn value_text(v: &Value) -> String {
    match v {
        Value::Null => String::new(),
        Value::String(s) => match serde_json::from_str::<Value>(s) {
            Ok(inner @ (Value::Object(_) | Value::Array(_))) => serde_json::to_string_pretty(&inner).unwrap_or_else(|_| s.clone()),
            _ => s.clone(),
        },
        other => serde_json::to_string_pretty(other).unwrap_or_default(),
    }
}
