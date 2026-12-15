//! 两个包装控件：
//! - `ZoomGuard`：按住 Ctrl 时截获滚轮，变成缩放消息，不让里面的列表跟着滚。
//! - `Slide`：侧栏推拉。子内容始终按完整宽度布局，只改外框宽度并把子内容向左平移，
//!   动画过程中侧栏文字不重排，主区域被同步推开。
use iced::advanced::layout::{self, Layout};
use iced::advanced::renderer;
use iced::advanced::widget::{Operation, Tree, tree};
use iced::advanced::{Clipboard, Shell, Widget, overlay};
use iced::mouse::{self, ScrollDelta};
use iced::{Element, Event, Length, Point, Rectangle, Size, Vector, keyboard, window};

pub struct ZoomGuard<'a, Message, Theme, Renderer> {
    content: Element<'a, Message, Theme, Renderer>,
    on_zoom: fn(f32) -> Message,
}

#[derive(Default)]
struct ZoomState {
    ctrl: bool,
}

pub fn zoom_guard<'a, Message, Theme, Renderer>(
    content: impl Into<Element<'a, Message, Theme, Renderer>>,
    on_zoom: fn(f32) -> Message,
) -> ZoomGuard<'a, Message, Theme, Renderer> {
    ZoomGuard { content: content.into(), on_zoom }
}

impl<Message, Theme, Renderer> Widget<Message, Theme, Renderer> for ZoomGuard<'_, Message, Theme, Renderer>
where
    Renderer: renderer::Renderer,
{
    fn tag(&self) -> tree::Tag {
        tree::Tag::of::<ZoomState>()
    }
    fn state(&self) -> tree::State {
        tree::State::new(ZoomState::default())
    }
    fn children(&self) -> Vec<Tree> {
        vec![Tree::new(&self.content)]
    }
    fn diff(&self, tree: &mut Tree) {
        tree.diff_children(std::slice::from_ref(&self.content));
    }
    fn size(&self) -> Size<Length> {
        self.content.as_widget().size()
    }
    fn layout(&mut self, tree: &mut Tree, renderer: &Renderer, limits: &layout::Limits) -> layout::Node {
        self.content.as_widget_mut().layout(&mut tree.children[0], renderer, limits)
    }
    fn operate(&mut self, tree: &mut Tree, layout: Layout<'_>, renderer: &Renderer, operation: &mut dyn Operation) {
        self.content.as_widget_mut().operate(&mut tree.children[0], layout, renderer, operation);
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
        let state = tree.state.downcast_mut::<ZoomState>();
        match event {
            Event::Keyboard(keyboard::Event::ModifiersChanged(m)) => state.ctrl = m.control(),
            Event::Window(window::Event::Unfocused) => state.ctrl = false,
            Event::Mouse(mouse::Event::WheelScrolled { delta }) if state.ctrl => {
                let lines = match delta {
                    ScrollDelta::Lines { y, .. } => *y,
                    ScrollDelta::Pixels { y, .. } => *y / 60.0,
                };
                if lines != 0.0 {
                    shell.publish((self.on_zoom)(lines));
                }
                shell.capture_event();
                return;
            }
            _ => {}
        }
        self.content
            .as_widget_mut()
            .update(&mut tree.children[0], event, layout, cursor, renderer, clipboard, shell, viewport);
    }
    fn draw(
        &self,
        tree: &Tree,
        renderer: &mut Renderer,
        theme: &Theme,
        style: &renderer::Style,
        layout: Layout<'_>,
        cursor: mouse::Cursor,
        viewport: &Rectangle,
    ) {
        self.content.as_widget().draw(&tree.children[0], renderer, theme, style, layout, cursor, viewport);
    }
    fn mouse_interaction(
        &self,
        tree: &Tree,
        layout: Layout<'_>,
        cursor: mouse::Cursor,
        viewport: &Rectangle,
        renderer: &Renderer,
    ) -> mouse::Interaction {
        self.content.as_widget().mouse_interaction(&tree.children[0], layout, cursor, viewport, renderer)
    }
    fn overlay<'b>(
        &'b mut self,
        tree: &'b mut Tree,
        layout: Layout<'b>,
        renderer: &Renderer,
        viewport: &Rectangle,
        translation: Vector,
    ) -> Option<overlay::Element<'b, Message, Theme, Renderer>> {
        self.content.as_widget_mut().overlay(&mut tree.children[0], layout, renderer, viewport, translation)
    }
}

impl<'a, Message: 'a, Theme: 'a, Renderer: renderer::Renderer + 'a> From<ZoomGuard<'a, Message, Theme, Renderer>>
    for Element<'a, Message, Theme, Renderer>
{
    fn from(w: ZoomGuard<'a, Message, Theme, Renderer>) -> Self {
        Element::new(w)
    }
}

pub struct Slide<'a, Message, Theme, Renderer> {
    content: Element<'a, Message, Theme, Renderer>,
    full: f32,
    visible: f32,
    from_right: bool,
}

pub fn slide<'a, Message, Theme, Renderer>(
    content: impl Into<Element<'a, Message, Theme, Renderer>>,
    full: f32,
    visible: f32,
) -> Slide<'a, Message, Theme, Renderer> {
    Slide { content: content.into(), full, visible: visible.clamp(0.0, full), from_right: false }
}

/// 右侧面板：内容贴左边布局，露出的是面板左侧，像从窗口右缘推进来。
pub fn slide_right<'a, Message, Theme, Renderer>(
    content: impl Into<Element<'a, Message, Theme, Renderer>>,
    full: f32,
    visible: f32,
) -> Slide<'a, Message, Theme, Renderer> {
    Slide { content: content.into(), full, visible: visible.clamp(0.0, full), from_right: true }
}

impl<Message, Theme, Renderer> Widget<Message, Theme, Renderer> for Slide<'_, Message, Theme, Renderer>
where
    Renderer: renderer::Renderer,
{
    fn children(&self) -> Vec<Tree> {
        vec![Tree::new(&self.content)]
    }
    fn diff(&self, tree: &mut Tree) {
        tree.diff_children(std::slice::from_ref(&self.content));
    }
    fn size(&self) -> Size<Length> {
        Size::new(Length::Fixed(self.visible), Length::Fill)
    }
    fn layout(&mut self, tree: &mut Tree, renderer: &Renderer, limits: &layout::Limits) -> layout::Node {
        let height = limits.max().height;
        let inner = layout::Limits::new(Size::new(self.full, 0.0), Size::new(self.full, height));
        let child = self
            .content
            .as_widget_mut()
            .layout(&mut tree.children[0], renderer, &inner)
            .move_to(Point::new(if self.from_right { 0.0 } else { self.visible - self.full }, 0.0));
        layout::Node::with_children(Size::new(self.visible, height), vec![child])
    }
    fn operate(&mut self, tree: &mut Tree, layout: Layout<'_>, renderer: &Renderer, operation: &mut dyn Operation) {
        if let Some(child) = layout.children().next() {
            self.content.as_widget_mut().operate(&mut tree.children[0], child, renderer, operation);
        }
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
        if self.visible < 1.0 {
            return;
        }
        // 被推出可视范围的那部分不接受指针。
        let bounds = layout.bounds();
        let cursor = if cursor.is_over(bounds) { cursor } else { mouse::Cursor::Unavailable };
        if let Some(child) = layout.children().next() {
            self.content
                .as_widget_mut()
                .update(&mut tree.children[0], event, child, cursor, renderer, clipboard, shell, &bounds);
        }
        let _ = viewport;
    }
    fn draw(
        &self,
        tree: &Tree,
        renderer: &mut Renderer,
        theme: &Theme,
        style: &renderer::Style,
        layout: Layout<'_>,
        cursor: mouse::Cursor,
        viewport: &Rectangle,
    ) {
        let bounds = layout.bounds();
        if self.visible < 0.5 {
            return;
        }
        let Some(clip) = bounds.intersection(viewport) else { return };
        if let Some(child) = layout.children().next() {
            renderer.with_layer(clip, |renderer| {
                self.content.as_widget().draw(&tree.children[0], renderer, theme, style, child, cursor, &clip);
            });
        }
    }
    fn mouse_interaction(
        &self,
        tree: &Tree,
        layout: Layout<'_>,
        cursor: mouse::Cursor,
        viewport: &Rectangle,
        renderer: &Renderer,
    ) -> mouse::Interaction {
        let bounds = layout.bounds();
        match layout.children().next() {
            Some(child) if cursor.is_over(bounds) => {
                self.content.as_widget().mouse_interaction(&tree.children[0], child, cursor, viewport, renderer)
            }
            _ => mouse::Interaction::None,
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
        let child = layout.children().next()?;
        self.content.as_widget_mut().overlay(&mut tree.children[0], child, renderer, viewport, translation)
    }
}

impl<'a, Message: 'a, Theme: 'a, Renderer: renderer::Renderer + 'a> From<Slide<'a, Message, Theme, Renderer>>
    for Element<'a, Message, Theme, Renderer>
{
    fn from(w: Slide<'a, Message, Theme, Renderer>) -> Self {
        Element::new(w)
    }
}

// ---------- 锚定弹出层 ----------

/// 点击触发的弹出菜单：贴着 `base` 的上方或下方浮出，不占布局空间；点外面或按 Esc 关闭。
pub struct Popup<'a, Message, Theme, Renderer> {
    base: Element<'a, Message, Theme, Renderer>,
    popup: Option<Element<'a, Message, Theme, Renderer>>,
    gap: f32,
    above: bool,
    align_right: bool,
    on_dismiss: Message,
}

/// 弹出菜单打开的时刻和当前帧时刻，用来做展开动画。
struct PopState {
    opened: Option<std::time::Instant>,
    now: std::cell::Cell<std::time::Instant>,
}

const POP_MS: f32 = 170.0;

pub fn popup<'a, Message, Theme, Renderer>(
    base: impl Into<Element<'a, Message, Theme, Renderer>>,
    popup: Option<Element<'a, Message, Theme, Renderer>>,
    above: bool,
    align_right: bool,
    gap: f32,
    on_dismiss: Message,
) -> Popup<'a, Message, Theme, Renderer> {
    Popup { base: base.into(), popup, gap, above, align_right, on_dismiss }
}

impl<Message: Clone, Theme, Renderer> Widget<Message, Theme, Renderer> for Popup<'_, Message, Theme, Renderer>
where
    Renderer: renderer::Renderer,
{
    fn tag(&self) -> tree::Tag {
        tree::Tag::of::<PopState>()
    }
    fn state(&self) -> tree::State {
        let now = std::time::Instant::now();
        tree::State::new(PopState { opened: self.popup.is_some().then_some(now), now: std::cell::Cell::new(now) })
    }
    fn children(&self) -> Vec<Tree> {
        let mut v = vec![Tree::new(&self.base)];
        if let Some(p) = &self.popup {
            v.push(Tree::new(p));
        }
        v
    }
    fn diff(&self, tree: &mut Tree) {
        let st = tree.state.downcast_mut::<PopState>();
        match (&self.popup, st.opened) {
            (Some(_), None) => st.opened = Some(std::time::Instant::now()),
            (None, Some(_)) => st.opened = None,
            _ => {}
        }
        match &self.popup {
            Some(p) => tree.diff_children(&[&self.base, p]),
            None => tree.diff_children(std::slice::from_ref(&self.base)),
        }
    }
    fn size(&self) -> Size<Length> {
        self.base.as_widget().size()
    }
    fn size_hint(&self) -> Size<Length> {
        self.base.as_widget().size_hint()
    }
    fn layout(&mut self, tree: &mut Tree, renderer: &Renderer, limits: &layout::Limits) -> layout::Node {
        self.base.as_widget_mut().layout(&mut tree.children[0], renderer, limits)
    }
    fn operate(&mut self, tree: &mut Tree, layout: Layout<'_>, renderer: &Renderer, operation: &mut dyn Operation) {
        self.base.as_widget_mut().operate(&mut tree.children[0], layout, renderer, operation);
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
        self.base
            .as_widget_mut()
            .update(&mut tree.children[0], event, layout, cursor, renderer, clipboard, shell, viewport);
    }
    fn draw(
        &self,
        tree: &Tree,
        renderer: &mut Renderer,
        theme: &Theme,
        style: &renderer::Style,
        layout: Layout<'_>,
        cursor: mouse::Cursor,
        viewport: &Rectangle,
    ) {
        self.base.as_widget().draw(&tree.children[0], renderer, theme, style, layout, cursor, viewport);
    }
    fn mouse_interaction(
        &self,
        tree: &Tree,
        layout: Layout<'_>,
        cursor: mouse::Cursor,
        viewport: &Rectangle,
        renderer: &Renderer,
    ) -> mouse::Interaction {
        self.base.as_widget().mouse_interaction(&tree.children[0], layout, cursor, viewport, renderer)
    }
    fn overlay<'b>(
        &'b mut self,
        tree: &'b mut Tree,
        layout: Layout<'b>,
        renderer: &Renderer,
        viewport: &Rectangle,
        translation: Vector,
    ) -> Option<overlay::Element<'b, Message, Theme, Renderer>> {
        let anchor = layout.bounds() + translation;
        let Tree { state: own, children, .. } = tree;
        let pop = own.downcast_ref::<PopState>();
        let (base_tree, rest) = children.split_at_mut(1);
        match (&mut self.popup, rest.first_mut()) {
            (Some(popup), Some(state)) => Some(overlay::Element::new(Box::new(PopupOverlay {
                content: popup,
                state,
                pop,
                anchor,
                gap: self.gap,
                above: self.above,
                align_right: self.align_right,
                on_dismiss: self.on_dismiss.clone(),
            }))),
            _ => self.base.as_widget_mut().overlay(&mut base_tree[0], layout, renderer, viewport, translation),
        }
    }
}

struct PopupOverlay<'a, 'b, Message, Theme, Renderer> {
    content: &'b mut Element<'a, Message, Theme, Renderer>,
    state: &'b mut Tree,
    pop: &'b PopState,
    anchor: Rectangle,
    gap: f32,
    above: bool,
    align_right: bool,
    on_dismiss: Message,
}

impl<Message, Theme, Renderer> PopupOverlay<'_, '_, Message, Theme, Renderer> {
    fn reveal(&self) -> f32 {
        match self.pop.opened {
            Some(t) => crate::anim::progress(t, self.pop.now.get(), crate::anim::dur(POP_MS)),
            None => 1.0,
        }
    }
}

impl<Message: Clone, Theme, Renderer> overlay::Overlay<Message, Theme, Renderer>
    for PopupOverlay<'_, '_, Message, Theme, Renderer>
where
    Renderer: renderer::Renderer,
{
    fn layout(&mut self, renderer: &Renderer, bounds: Size) -> layout::Node {
        let limits = layout::Limits::new(Size::ZERO, bounds);
        let node = self.content.as_widget_mut().layout(self.state, renderer, &limits);
        let size = node.size();
        let x = if self.align_right { self.anchor.x + self.anchor.width - size.width } else { self.anchor.x };
        let x = x.min(bounds.width - size.width - 8.0).max(8.0);
        let y = if self.above {
            self.anchor.y - self.gap - size.height
        } else {
            self.anchor.y + self.anchor.height + self.gap
        };
        let y = y.min(bounds.height - size.height - 8.0).max(8.0);
        node.move_to(Point::new(x, y))
    }
    fn draw(&self, renderer: &mut Renderer, theme: &Theme, style: &renderer::Style, layout: Layout<'_>, cursor: mouse::Cursor) {
        let bounds = layout.bounds();
        let k = crate::anim::ease(self.reveal());
        if k >= 1.0 {
            self.content.as_widget().draw(self.state, renderer, theme, style, layout, cursor, &bounds);
            return;
        }
        // 从锚点那一侧展开：裁剪框逐渐长高，内容同时贴着锚点滑出几像素。
        let m = 32.0;
        let full = Rectangle { x: bounds.x - m, y: bounds.y - m, width: bounds.width + 2.0 * m, height: bounds.height + 2.0 * m };
        let h = (full.height * k).max(1.0);
        let clip = if self.above { Rectangle { y: full.y + full.height - h, height: h, ..full } } else { Rectangle { height: h, ..full } };
        let dy = (1.0 - k) * if self.above { 8.0 } else { -8.0 };
        renderer.with_layer(clip, |r| {
            r.with_translation(Vector::new(0.0, dy), |r| {
                self.content.as_widget().draw(self.state, r, theme, style, layout, cursor, &bounds);
            });
        });
    }
    fn operate(&mut self, layout: Layout<'_>, renderer: &Renderer, operation: &mut dyn Operation) {
        self.content.as_widget_mut().operate(self.state, layout, renderer, operation);
    }
    fn update(
        &mut self,
        event: &Event,
        layout: Layout<'_>,
        cursor: mouse::Cursor,
        renderer: &Renderer,
        clipboard: &mut dyn Clipboard,
        shell: &mut Shell<'_, Message>,
    ) {
        let bounds = layout.bounds();
        if let Event::Window(window::Event::RedrawRequested(now)) = event {
            self.pop.now.set(*now);
            if self.reveal() < 1.0 {
                shell.request_redraw();
            }
        }
        self.content.as_widget_mut().update(self.state, event, layout, cursor, renderer, clipboard, shell, &bounds);
        match event {
            Event::Mouse(mouse::Event::ButtonPressed(_)) => {
                if !cursor.is_over(bounds) && !cursor.is_over(self.anchor) {
                    shell.publish(self.on_dismiss.clone());
                }
            }
            Event::Keyboard(keyboard::Event::KeyPressed { key: keyboard::Key::Named(keyboard::key::Named::Escape), .. }) => {
                shell.publish(self.on_dismiss.clone());
            }
            _ => {}
        }
    }
    fn mouse_interaction(&self, layout: Layout<'_>, cursor: mouse::Cursor, renderer: &Renderer) -> mouse::Interaction {
        let bounds = layout.bounds();
        self.content.as_widget().mouse_interaction(self.state, layout, cursor, &bounds, renderer)
    }
}

impl<'a, Message: Clone + 'a, Theme: 'a, Renderer: renderer::Renderer + 'a> From<Popup<'a, Message, Theme, Renderer>>
    for Element<'a, Message, Theme, Renderer>
{
    fn from(w: Popup<'a, Message, Theme, Renderer>) -> Self {
        Element::new(w)
    }
}
