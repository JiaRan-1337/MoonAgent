//! 带过渡的控件。iced 自带的 button / toggler 状态一变样式就硬切，这里改成按帧插值：
//! - `button`：悬停、按下、禁用、选中（样式函数返回值变了）都在新旧样式之间缓动；
//! - `switch`：开关滑块平滑滑过去，底色、悬停色一起渐变。
//! 所有时长都除以设置里的「动画速度」。
use iced::advanced::layout::{self, Layout};
use iced::advanced::renderer;
use iced::advanced::widget::{Operation, Tree, tree};
use iced::advanced::{Clipboard, Renderer as _, Shell, Widget, overlay};
use iced::border::Radius;
use iced::{Background, Border, Color, Element, Event, Length, Padding, Rectangle, Shadow, Size, Theme, Vector};
use iced::{mouse, touch, window};
use std::cell::{Cell, RefCell};
use std::sync::atomic::{AtomicU32, Ordering};
use std::time::{Duration, Instant};

type Renderer = iced::Renderer;

/// 动画速度倍率（1.0 = 100%）。按位存 f32。
static MOTION: AtomicU32 = AtomicU32::new(0x3f80_0000);

pub fn set_motion(m: f32) {
    MOTION.store(m.clamp(0.25, 4.0).to_bits(), Ordering::Relaxed);
}

fn motion() -> f32 {
    f32::from_bits(MOTION.load(Ordering::Relaxed))
}

/// 基准毫秒数换算成实际时长。
pub fn dur(base_ms: f32) -> Duration {
    Duration::from_secs_f32(base_ms / 1000.0 / motion())
}

pub fn ease(t: f32) -> f32 {
    1.0 - (1.0 - t.clamp(0.0, 1.0)).powi(3)
}

/// 线性进度 0..=1。
pub fn progress(start: Instant, now: Instant, len: Duration) -> f32 {
    if len.is_zero() {
        return 1.0;
    }
    (now.saturating_duration_since(start).as_secs_f32() / len.as_secs_f32()).min(1.0)
}

pub trait Lerp: Copy + PartialEq {
    fn lerp(self, to: Self, k: f32) -> Self;
}

impl Lerp for f32 {
    fn lerp(self, to: f32, k: f32) -> f32 {
        self + (to - self) * k
    }
}

impl Lerp for Color {
    fn lerp(self, to: Color, k: f32) -> Color {
        // 一端全透明时借另一端的颜色，免得渐变中间发灰发黑。
        let a = if self.a <= 0.0 { Color { a: 0.0, ..to } } else { self };
        let b = if to.a <= 0.0 { Color { a: 0.0, ..self } } else { to };
        Color { r: a.r.lerp(b.r, k), g: a.g.lerp(b.g, k), b: a.b.lerp(b.b, k), a: a.a.lerp(b.a, k) }
    }
}

impl Lerp for Vector {
    fn lerp(self, to: Vector, k: f32) -> Vector {
        Vector::new(self.x.lerp(to.x, k), self.y.lerp(to.y, k))
    }
}

impl Lerp for Radius {
    fn lerp(self, to: Radius, k: f32) -> Radius {
        Radius {
            top_left: self.top_left.lerp(to.top_left, k),
            top_right: self.top_right.lerp(to.top_right, k),
            bottom_right: self.bottom_right.lerp(to.bottom_right, k),
            bottom_left: self.bottom_left.lerp(to.bottom_left, k),
        }
    }
}

impl Lerp for Border {
    fn lerp(self, to: Border, k: f32) -> Border {
        let a = if self.width <= 0.0 { Color::TRANSPARENT } else { self.color };
        let b = if to.width <= 0.0 { Color::TRANSPARENT } else { to.color };
        Border { color: a.lerp(b, k), width: self.width.lerp(to.width, k), radius: self.radius.lerp(to.radius, k) }
    }
}

impl Lerp for Shadow {
    fn lerp(self, to: Shadow, k: f32) -> Shadow {
        Shadow {
            color: self.color.lerp(to.color, k),
            offset: self.offset.lerp(to.offset, k),
            blur_radius: self.blur_radius.lerp(to.blur_radius, k),
        }
    }
}

fn lerp_bg(a: Background, b: Background, k: f32) -> Background {
    match (a, b) {
        (Background::Color(x), Background::Color(y)) => Background::Color(x.lerp(y, k)),
        _ if k < 0.5 => a,
        _ => b,
    }
}

fn lerp_opt_bg(a: Option<Background>, b: Option<Background>, k: f32) -> Option<Background> {
    let a = a.unwrap_or(Background::Color(Color::TRANSPARENT));
    let b = b.unwrap_or(Background::Color(Color::TRANSPARENT));
    match lerp_bg(a, b, k) {
        Background::Color(c) if c.a <= 0.0 => None,
        bg => Some(bg),
    }
}

impl Lerp for iced::widget::button::Style {
    fn lerp(self, to: Self, k: f32) -> Self {
        Self {
            background: lerp_opt_bg(self.background, to.background, k),
            text_color: self.text_color.lerp(to.text_color, k),
            border: self.border.lerp(to.border, k),
            shadow: self.shadow.lerp(to.shadow, k),
            snap: to.snap,
        }
    }
}

impl Lerp for iced::widget::toggler::Style {
    fn lerp(self, to: Self, k: f32) -> Self {
        Self {
            background: lerp_bg(self.background, to.background, k),
            background_border_width: self.background_border_width.lerp(to.background_border_width, k),
            background_border_color: self.background_border_color.lerp(to.background_border_color, k),
            foreground: lerp_bg(self.foreground, to.foreground, k),
            foreground_border_width: self.foreground_border_width.lerp(to.foreground_border_width, k),
            foreground_border_color: self.foreground_border_color.lerp(to.foreground_border_color, k),
            text_color: to.text_color,
            border_radius: to.border_radius,
            padding_ratio: self.padding_ratio.lerp(to.padding_ratio, k),
        }
    }
}

/// 一段从 `from` 缓动到 `to` 的值；目标变了就从当前位置重新出发，不跳变。
#[derive(Clone, Copy)]
pub struct Tween<T> {
    from: T,
    to: T,
    start: Instant,
    len: Duration,
}

impl<T: Lerp> Tween<T> {
    pub fn new(v: T, now: Instant) -> Self {
        Self { from: v, to: v, start: now, len: Duration::ZERO }
    }
    pub fn at(&self, now: Instant) -> T {
        let k = progress(self.start, now, self.len);
        if k >= 1.0 { self.to } else { self.from.lerp(self.to, ease(k)) }
    }
    pub fn go(&mut self, v: T, now: Instant, len: Duration) {
        if v != self.to {
            self.from = self.at(now);
            self.to = v;
            self.start = now;
            self.len = len;
        }
    }
    pub fn busy(&self, now: Instant) -> bool {
        progress(self.start, now, self.len) < 1.0
    }
}

pub mod button {
    use super::*;
    pub use iced::widget::button::{Status, Style};

    const HOVER_MS: f32 = 140.0;

    pub struct Button<'a, Message> {
        content: Element<'a, Message>,
        on_press: Option<Message>,
        width: Length,
        height: Length,
        padding: Padding,
        clip: bool,
        style: Box<dyn Fn(&Theme, Status) -> Style + 'a>,
        status: Option<Status>,
    }

    pub fn button<'a, Message>(content: impl Into<Element<'a, Message>>) -> Button<'a, Message> {
        let content = content.into();
        let size = content.as_widget().size_hint();
        Button {
            content,
            on_press: None,
            width: size.width.fluid(),
            height: size.height.fluid(),
            padding: Padding { top: 5.0, bottom: 5.0, right: 10.0, left: 10.0 },
            clip: false,
            style: Box::new(iced::widget::button::primary),
            status: None,
        }
    }

    impl<'a, Message> Button<'a, Message> {
        pub fn width(mut self, w: impl Into<Length>) -> Self {
            self.width = w.into();
            self
        }
        pub fn height(mut self, h: impl Into<Length>) -> Self {
            self.height = h.into();
            self
        }
        pub fn padding(mut self, p: impl Into<Padding>) -> Self {
            self.padding = p.into();
            self
        }
        pub fn on_press(mut self, m: Message) -> Self {
            self.on_press = Some(m);
            self
        }
        pub fn on_press_maybe(mut self, m: Option<Message>) -> Self {
            self.on_press = m;
            self
        }
        pub fn clip(mut self, clip: bool) -> Self {
            self.clip = clip;
            self
        }
        pub fn style(mut self, f: impl Fn(&Theme, Status) -> Style + 'a) -> Self {
            self.style = Box::new(f);
            self
        }
    }

    struct State {
        pressed: bool,
        look: Cell<Option<Tween<Style>>>,
        now: Cell<Instant>,
        theme: RefCell<Option<Theme>>,
    }

    impl Default for State {
        fn default() -> Self {
            Self { pressed: false, look: Cell::new(None), now: Cell::new(Instant::now()), theme: RefCell::new(None) }
        }
    }

    impl<Message: Clone> Widget<Message, Theme, Renderer> for Button<'_, Message> {
        fn tag(&self) -> tree::Tag {
            tree::Tag::of::<State>()
        }
        fn state(&self) -> tree::State {
            tree::State::new(State::default())
        }
        fn children(&self) -> Vec<Tree> {
            vec![Tree::new(&self.content)]
        }
        fn diff(&self, tree: &mut Tree) {
            tree.diff_children(std::slice::from_ref(&self.content));
        }
        fn size(&self) -> Size<Length> {
            Size::new(self.width, self.height)
        }
        fn layout(&mut self, tree: &mut Tree, renderer: &Renderer, limits: &layout::Limits) -> layout::Node {
            layout::padded(limits, self.width, self.height, self.padding, |limits| {
                self.content.as_widget_mut().layout(&mut tree.children[0], renderer, limits)
            })
        }
        fn operate(&mut self, tree: &mut Tree, layout: Layout<'_>, renderer: &Renderer, operation: &mut dyn Operation) {
            operation.container(None, layout.bounds());
            operation.traverse(&mut |operation| {
                self.content.as_widget_mut().operate(
                    &mut tree.children[0],
                    layout.children().next().unwrap(),
                    renderer,
                    operation,
                );
            });
        }
        fn update(
            &mut self,
            tree: &mut Tree,
            event: &Event,
            layout: Layout<'_>,
            cursor: mouse::Cursor,
            renderer: &Renderer,
            clipboard: &mut dyn Clipboard,
            shell: &mut Shell<'_, Message>,
            viewport: &Rectangle,
        ) {
            self.content.as_widget_mut().update(
                &mut tree.children[0],
                event,
                layout.children().next().unwrap(),
                cursor,
                renderer,
                clipboard,
                shell,
                viewport,
            );
            if shell.is_event_captured() {
                return;
            }
            let state = tree.state.downcast_mut::<State>();
            match event {
                Event::Mouse(mouse::Event::ButtonPressed(mouse::Button::Left))
                | Event::Touch(touch::Event::FingerPressed { .. }) => {
                    if self.on_press.is_some() && cursor.is_over(layout.bounds()) {
                        state.pressed = true;
                        shell.capture_event();
                    }
                }
                Event::Mouse(mouse::Event::ButtonReleased(mouse::Button::Left))
                | Event::Touch(touch::Event::FingerLifted { .. }) => {
                    if let Some(msg) = &self.on_press {
                        if state.pressed {
                            state.pressed = false;
                            if cursor.is_over(layout.bounds()) {
                                shell.publish(msg.clone());
                            }
                            shell.capture_event();
                        }
                    }
                }
                Event::Touch(touch::Event::FingerLost { .. }) => state.pressed = false,
                _ => {}
            }
            let current = if self.on_press.is_none() {
                Status::Disabled
            } else if cursor.is_over(layout.bounds()) {
                if state.pressed { Status::Pressed } else { Status::Hovered }
            } else {
                Status::Active
            };
            if let Event::Window(window::Event::RedrawRequested(now)) = event {
                self.status = Some(current);
                state.now.set(*now);
                // 样式在这里算目标值：选中态这类由外部数据带来的变化也能触发过渡。
                if let Some(theme) = state.theme.borrow().as_ref() {
                    let target = (self.style)(theme, current);
                    let mut look = state.look.get().unwrap_or_else(|| Tween::new(target, *now));
                    look.go(target, *now, dur(HOVER_MS));
                    state.look.set(Some(look));
                    if look.busy(*now) {
                        shell.request_redraw();
                    }
                }
            } else if self.status.is_some_and(|s| s != current) {
                shell.request_redraw();
            }
        }
        fn draw(
            &self,
            tree: &Tree,
            renderer: &mut Renderer,
            theme: &Theme,
            _style: &renderer::Style,
            layout: Layout<'_>,
            cursor: mouse::Cursor,
            viewport: &Rectangle,
        ) {
            let state = tree.state.downcast_ref::<State>();
            {
                let mut kept = state.theme.borrow_mut();
                if kept.as_ref() != Some(theme) {
                    *kept = Some(theme.clone());
                }
            }
            let style = match state.look.get() {
                Some(look) => look.at(state.now.get()),
                None => {
                    // 第一次出现：直接用目标样式，不做进场动画。
                    let s = (self.style)(theme, self.status.unwrap_or(Status::Active));
                    state.look.set(Some(Tween::new(s, state.now.get())));
                    s
                }
            };
            let bounds = layout.bounds();
            if style.background.is_some() || style.border.width > 0.0 || style.shadow.color.a > 0.0 {
                renderer.fill_quad(
                    renderer::Quad { bounds, border: style.border, shadow: style.shadow, snap: style.snap },
                    style.background.unwrap_or(Background::Color(Color::TRANSPARENT)),
                );
            }
            let viewport = if self.clip { bounds.intersection(viewport).unwrap_or(*viewport) } else { *viewport };
            self.content.as_widget().draw(
                &tree.children[0],
                renderer,
                theme,
                &renderer::Style { text_color: style.text_color },
                layout.children().next().unwrap(),
                cursor,
                &viewport,
            );
        }
        fn mouse_interaction(
            &self,
            _tree: &Tree,
            layout: Layout<'_>,
            cursor: mouse::Cursor,
            _viewport: &Rectangle,
            _renderer: &Renderer,
        ) -> mouse::Interaction {
            if cursor.is_over(layout.bounds()) && self.on_press.is_some() {
                mouse::Interaction::Pointer
            } else {
                mouse::Interaction::default()
            }
        }
        fn overlay<'b>(
            &'b mut self,
            tree: &'b mut Tree,
            layout: Layout<'b>,
            renderer: &Renderer,
            viewport: &Rectangle,
            translation: Vector,
        ) -> Option<overlay::Element<'b, Message, Theme, Renderer>> {
            self.content.as_widget_mut().overlay(
                &mut tree.children[0],
                layout.children().next().unwrap(),
                renderer,
                viewport,
                translation,
            )
        }
    }

    impl<'a, Message: Clone + 'a> From<Button<'a, Message>> for Element<'a, Message> {
        fn from(b: Button<'a, Message>) -> Self {
            Element::new(b)
        }
    }
}

pub use button::button;

pub mod switch {
    use super::*;
    use iced::widget::toggler::{self, Status};

    const SLIDE_MS: f32 = 220.0;
    const HOVER_MS: f32 = 140.0;

    pub struct Switch<'a, Message> {
        on: bool,
        on_toggle: Option<Box<dyn Fn(bool) -> Message + 'a>>,
        size: f32,
    }

    pub fn switch<'a, Message>(on: bool) -> Switch<'a, Message> {
        Switch { on, on_toggle: None, size: 16.0 }
    }

    impl<'a, Message> Switch<'a, Message> {
        pub fn on_toggle(mut self, f: impl Fn(bool) -> Message + 'a) -> Self {
            self.on_toggle = Some(Box::new(f));
            self
        }
        pub fn size(mut self, s: f32) -> Self {
            self.size = s;
            self
        }
    }

    struct State {
        pos: Cell<Option<Tween<f32>>>,
        hover: Cell<Option<Tween<f32>>>,
        now: Cell<Instant>,
    }

    impl<Message> Widget<Message, Theme, Renderer> for Switch<'_, Message> {
        fn tag(&self) -> tree::Tag {
            tree::Tag::of::<State>()
        }
        fn state(&self) -> tree::State {
            tree::State::new(State { pos: Cell::new(None), hover: Cell::new(None), now: Cell::new(Instant::now()) })
        }
        fn size(&self) -> Size<Length> {
            Size::new(Length::Fixed(2.0 * self.size), Length::Fixed(self.size))
        }
        fn layout(&mut self, _tree: &mut Tree, _renderer: &Renderer, limits: &layout::Limits) -> layout::Node {
            layout::Node::new(limits.resolve(2.0 * self.size, self.size, Size::new(2.0 * self.size, self.size)))
        }
        fn update(
            &mut self,
            tree: &mut Tree,
            event: &Event,
            layout: Layout<'_>,
            cursor: mouse::Cursor,
            _renderer: &Renderer,
            _clipboard: &mut dyn Clipboard,
            shell: &mut Shell<'_, Message>,
            _viewport: &Rectangle,
        ) {
            let state = tree.state.downcast_mut::<State>();
            let over = self.on_toggle.is_some() && cursor.is_over(layout.bounds());
            match event {
                Event::Mouse(mouse::Event::ButtonPressed(mouse::Button::Left))
                | Event::Touch(touch::Event::FingerPressed { .. }) => {
                    if let (true, Some(f)) = (over, &self.on_toggle) {
                        shell.publish(f(!self.on));
                        shell.capture_event();
                    }
                }
                Event::Window(window::Event::RedrawRequested(now)) => {
                    state.now.set(*now);
                    let mut busy = false;
                    for (cell, target, ms) in [
                        (&state.pos, if self.on { 1.0 } else { 0.0 }, SLIDE_MS),
                        (&state.hover, if over { 1.0 } else { 0.0 }, HOVER_MS),
                    ] {
                        let mut t = cell.get().unwrap_or_else(|| Tween::new(target, *now));
                        t.go(target, *now, dur(ms));
                        busy |= t.busy(*now);
                        cell.set(Some(t));
                    }
                    if busy {
                        shell.request_redraw();
                    }
                }
                _ => {
                    let was = state.hover.get().map(|t| t.to > 0.5).unwrap_or(false);
                    if was != over {
                        shell.request_redraw();
                    }
                }
            }
        }
        fn draw(
            &self,
            tree: &Tree,
            renderer: &mut Renderer,
            theme: &Theme,
            _style: &renderer::Style,
            layout: Layout<'_>,
            _cursor: mouse::Cursor,
            _viewport: &Rectangle,
        ) {
            let state = tree.state.downcast_ref::<State>();
            let now = state.now.get();
            let k = state.pos.get().map(|t| t.at(now)).unwrap_or(if self.on { 1.0 } else { 0.0 });
            let h = state.hover.get().map(|t| t.at(now)).unwrap_or(0.0);
            let look = |on: bool| {
                if self.on_toggle.is_none() {
                    return toggler::default(theme, Status::Disabled { is_toggled: on });
                }
                let rest = toggler::default(theme, Status::Active { is_toggled: on });
                rest.lerp(toggler::default(theme, Status::Hovered { is_toggled: on }), h)
            };
            let style = look(false).lerp(look(true), k);
            let bounds = layout.bounds();
            let radius = style.border_radius.unwrap_or_else(|| Radius::new(bounds.height / 2.0));
            renderer.fill_quad(
                renderer::Quad {
                    bounds,
                    border: Border {
                        radius,
                        width: style.background_border_width,
                        color: style.background_border_color,
                    },
                    ..renderer::Quad::default()
                },
                style.background,
            );
            let pad = (style.padding_ratio * bounds.height).round();
            let knob = bounds.height - 2.0 * pad;
            renderer.fill_quad(
                renderer::Quad {
                    bounds: Rectangle {
                        x: bounds.x + pad + k * (bounds.width - bounds.height),
                        y: bounds.y + pad,
                        width: knob,
                        height: knob,
                    },
                    border: Border {
                        radius,
                        width: style.foreground_border_width,
                        color: style.foreground_border_color,
                    },
                    ..renderer::Quad::default()
                },
                style.foreground,
            );
        }
        fn mouse_interaction(
            &self,
            _tree: &Tree,
            layout: Layout<'_>,
            cursor: mouse::Cursor,
            _viewport: &Rectangle,
            _renderer: &Renderer,
        ) -> mouse::Interaction {
            if self.on_toggle.is_some() && cursor.is_over(layout.bounds()) {
                mouse::Interaction::Pointer
            } else {
                mouse::Interaction::default()
            }
        }
    }

    impl<'a, Message: 'a> From<Switch<'a, Message>> for Element<'a, Message> {
        fn from(s: Switch<'a, Message>) -> Self {
            Element::new(s)
        }
    }
}

pub use switch::switch;
