from __future__ import annotations

from dataclasses import dataclass

import mss


@dataclass(slots=True)
class ScreenRegionSelection:
    monitor_index: int
    left: int
    top: int
    width: int
    height: int

    def as_tuple(self) -> tuple[int, int, int, int]:
        return (self.left, self.top, self.width, self.height)

    def as_csv(self) -> str:
        return f"{self.left},{self.top},{self.width},{self.height}"


def select_screen_region(
    monitor_index: int = 1,
    *,
    title: str = "Selector OCR de captions",
) -> ScreenRegionSelection | None:
    try:
        import tkinter as tk
    except ImportError as exc:
        raise RuntimeError(
            "tkinter no esta disponible. En Ubuntu/Debian instala: sudo apt install python3-tk"
        ) from exc

    from PIL import Image, ImageTk

    with mss.mss() as sct:
        monitor = _resolve_monitor(sct, monitor_index)
        raw = sct.grab(monitor)

    image = Image.frombytes("RGB", raw.size, raw.rgb)
    root = tk.Tk()
    root.withdraw()
    root.title(title)
    root.configure(bg="black")
    root.overrideredirect(True)
    root.attributes("-topmost", True)
    try:
        root.attributes("-alpha", 0.995)
    except tk.TclError:
        pass
    try:
        root.tk.call("tk", "scaling", 1.0)
    except tk.TclError:
        pass
    root.geometry(
        f"{monitor['width']}x{monitor['height']}+{monitor['left']}+{monitor['top']}"
    )
    root.resizable(False, False)

    canvas = tk.Canvas(
        root,
        width=monitor["width"],
        height=monitor["height"],
        highlightthickness=0,
        bd=0,
        cursor="crosshair",
        takefocus=1,
    )
    canvas.pack(fill="both", expand=True)

    photo = ImageTk.PhotoImage(image=image)
    canvas.create_image(0, 0, anchor="nw", image=photo)
    canvas.image = photo

    canvas.create_rectangle(
        12,
        12,
        640,
        98,
        fill="#101010",
        outline="#39d353",
        width=2,
    )
    canvas.create_text(
        24,
        24,
        anchor="nw",
        fill="white",
        font=("TkDefaultFont", 11, "bold"),
        text="Seleccion OCR para captions",
    )
    canvas.create_text(
        24,
        50,
        anchor="nw",
        fill="white",
        font=("TkDefaultFont", 10),
        text=(
            "Arrastra con el mouse sobre la zona de subtitulos. "
            "Enter confirma. Esc cancela. R reinicia."
        ),
    )

    start_x = 0
    start_y = 0
    current_rect: int | None = None
    current_label: int | None = None
    selected: ScreenRegionSelection | None = None

    def clear_selection() -> None:
        nonlocal current_rect, current_label, selected
        if current_rect is not None:
            canvas.delete(current_rect)
            current_rect = None
        if current_label is not None:
            canvas.delete(current_label)
            current_label = None
        selected = None

    def draw_selection(x1: int, y1: int, x2: int, y2: int) -> None:
        nonlocal current_rect, current_label
        left = min(x1, x2)
        top = min(y1, y2)
        right = max(x1, x2)
        bottom = max(y1, y2)
        width = max(right - left, 1)
        height = max(bottom - top, 1)

        if current_rect is None:
            current_rect = canvas.create_rectangle(
                left,
                top,
                right,
                bottom,
                outline="#39d353",
                width=3,
            )
        else:
            canvas.coords(current_rect, left, top, right, bottom)

        label_text = f"x={left} y={top} w={width} h={height}"
        label_x = left + 8
        label_y = top - 24 if top >= 28 else top + 8
        if current_label is None:
            current_label = canvas.create_text(
                label_x,
                label_y,
                anchor="nw",
                fill="#39d353",
                font=("TkDefaultFont", 10, "bold"),
                text=label_text,
            )
        else:
            canvas.coords(current_label, label_x, label_y)
            canvas.itemconfigure(current_label, text=label_text)

    def on_press(event: tk.Event) -> None:
        nonlocal start_x, start_y
        start_x = int(canvas.canvasx(event.x))
        start_y = int(canvas.canvasy(event.y))
        clear_selection()

    def on_drag(event: tk.Event) -> None:
        x = int(canvas.canvasx(event.x))
        y = int(canvas.canvasy(event.y))
        draw_selection(start_x, start_y, x, y)

    def on_release(event: tk.Event) -> None:
        nonlocal selected
        x = int(canvas.canvasx(event.x))
        y = int(canvas.canvasy(event.y))
        left = min(start_x, x)
        top = min(start_y, y)
        width = abs(x - start_x)
        height = abs(y - start_y)
        if width < 12 or height < 12:
            clear_selection()
            return
        draw_selection(start_x, start_y, x, y)
        selected = ScreenRegionSelection(
            monitor_index=monitor_index,
            left=monitor["left"] + left,
            top=monitor["top"] + top,
            width=width,
            height=height,
        )

    def on_reset(_event: tk.Event | None = None) -> None:
        clear_selection()

    def on_cancel(_event: tk.Event | None = None) -> None:
        nonlocal selected
        selected = None
        root.quit()

    def on_confirm(_event: tk.Event | None = None) -> None:
        if selected is None:
            return
        root.quit()

    def on_confirm_any(_event: tk.Event | None = None) -> None:
        root.after(0, on_confirm)

    def on_cancel_any(_event: tk.Event | None = None) -> None:
        root.after(0, on_cancel)

    def on_reset_any(_event: tk.Event | None = None) -> None:
        root.after(0, on_reset)

    canvas.bind("<ButtonPress-1>", on_press)
    canvas.bind("<B1-Motion>", on_drag)
    canvas.bind("<ButtonRelease-1>", on_release)
    root.bind_all("<Escape>", on_cancel_any)
    root.bind_all("<Return>", on_confirm_any)
    root.bind_all("<KP_Enter>", on_confirm_any)
    root.bind_all("<r>", on_reset_any)
    root.bind_all("<R>", on_reset_any)
    root.protocol("WM_DELETE_WINDOW", on_cancel)

    keyboard_listener = _create_selector_key_listener(
        on_confirm=lambda: root.after(0, on_confirm),
        on_cancel=lambda: root.after(0, on_cancel),
        on_reset=lambda: root.after(0, on_reset),
    )

    try:
        root.deiconify()
        root.update_idletasks()
        root.lift()
        root.focus_force()
        canvas.focus_set()
        try:
            root.grab_set()
        except tk.TclError:
            pass
        if keyboard_listener is not None:
            keyboard_listener.start()
        root.mainloop()
        return selected
    finally:
        if keyboard_listener is not None:
            keyboard_listener.stop()
        root.destroy()


def _resolve_monitor(sct: mss.mss, monitor_index: int) -> dict[str, int]:
    monitors = sct.monitors
    if len(monitors) <= 1:
        raise RuntimeError("No se detectaron monitores utilizables.")

    resolved_index = monitor_index
    if resolved_index < 1 or resolved_index >= len(monitors):
        resolved_index = 1
    monitor = monitors[resolved_index]
    return {
        "left": int(monitor["left"]),
        "top": int(monitor["top"]),
        "width": int(monitor["width"]),
        "height": int(monitor["height"]),
    }


def _create_selector_key_listener(*, on_confirm, on_cancel, on_reset):
    try:
        from pynput import keyboard
    except Exception:
        return None

    def _handle_press(key) -> None:
        if key in {keyboard.Key.enter, keyboard.Key.esc}:
            if key == keyboard.Key.enter:
                on_confirm()
            else:
                on_cancel()
            return

        char = getattr(key, "char", None)
        if char and char.lower() == "r":
            on_reset()

    return keyboard.Listener(on_press=_handle_press)
