use std::sync::{LazyLock, atomic::{AtomicUsize, Ordering}};
use std::collections::HashMap;

pub const LANGUAGES: [(&str, &str); 4] = [("zh-CN", "简体中文"), ("en", "English"), ("ja", "日本語"), ("ru", "Русский")];
static INDEX: AtomicUsize = AtomicUsize::new(0);
static MESSAGES: LazyLock<HashMap<String, [String; 3]>> = LazyLock::new(|| {
    let data = include_str!("../../src/openmoon/web/messages.js");
    serde_json::from_str(data.trim().trim_start_matches("window.MoonMessages = ").trim_end_matches(';')).expect("invalid translation catalog")
});

pub fn language() -> &'static str { LANGUAGES[INDEX.load(Ordering::Relaxed)].0 }
pub fn select(code: &str) {
    INDEX.store(LANGUAGES.iter().position(|(id, _)| *id == code).unwrap_or(0), Ordering::Relaxed);
}
pub fn tr(key: &str) -> &str {
    let index = INDEX.load(Ordering::Relaxed);
    if index == 0 { return key; }
    MESSAGES.get(key).map_or(key, |row| row[index-1].as_str())
}
pub fn title(s: &str) -> &str { if s == "新对话" { tr(s) } else { s } }

macro_rules! localized {
    ($zh:literal, $en:literal, $ja:literal, $ru:literal $(, $arg:expr)*) => {
        match crate::i18n::language() {
            "en" => format!($en $(, $arg)*),
            "ja" => format!($ja $(, $arg)*),
            "ru" => format!($ru $(, $arg)*),
            _ => format!($zh $(, $arg)*),
        }
    };
}
