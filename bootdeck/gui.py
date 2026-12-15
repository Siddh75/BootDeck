"""GTK4 / libadwaita editor for automations.yaml.

The GUI only edits the file. The daemons notice the change within a few
seconds and reload, so closing this window never stops anything.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import threading
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

import yaml  # noqa: E402

from . import config, external, status  # noqa: E402
from .engine import describe_trigger  # noqa: E402
from .plugin import load_plugins, plugin_dirs  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
USER = os.environ.get("USER") or os.getlogin()


def _tilde(path) -> str:
    """/home/you/.config/x -> ~/.config/x, for display."""
    home = str(Path.home())
    p = str(path)
    return "~" + p[len(home):] if p == home or p.startswith(home + "/") else p


def _dump(value) -> str:
    if value in (None, {}, []):
        return ""
    return yaml.safe_dump(value, sort_keys=False, allow_unicode=True, default_flow_style=False)


def _text_view(text: str) -> tuple[Gtk.ScrolledWindow, Gtk.TextBuffer]:
    view = Gtk.TextView(monospace=True, top_margin=8, bottom_margin=8, left_margin=8, right_margin=8)
    view.get_buffer().set_text(text)
    view.add_css_class("card")
    scroller = Gtk.ScrolledWindow(child=view, min_content_height=120, vexpand=True)
    return scroller, view.get_buffer()


def _buffer_text(buf: Gtk.TextBuffer) -> str:
    return buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False)


def installed_apps(include_hidden: bool = False) -> list[Gio.AppInfo]:
    """Every app with a .desktop file, sorted by name (what Activities shows, by default)."""
    apps = [a for a in Gio.AppInfo.get_all() if a.get_id() and (include_hidden or a.should_show())]
    return sorted(apps, key=lambda a: (a.get_display_name() or a.get_id()).lower())


def app_id(app: Gio.AppInfo) -> str:
    return app.get_id().removesuffix(".desktop")


class AppCompletion:
    """Inline app dropdown for a YAML TextView.

    While the cursor is in the value after `desktop:` (block style
    `desktop: fire` or flow style `{type: launch, desktop: fire}`), a popup
    under the cursor lists installed apps matching what you've typed.
    Up/Down move, Enter or Tab inserts the app id, Esc closes; clicking works too.
    """

    VALUE = re.compile(r"""desktop:[ \t]*(["']?)([^,}"'\n]*)$""")
    MAX_ROWS = 60

    def __init__(self, view: Gtk.TextView):
        self.view, self.buf = view, view.get_buffer()
        self.apps = [(a, " ".join([a.get_display_name() or "", a.get_name() or "", app_id(a),
                                   a.get_description() or "", a.get_executable() or "",
                                   *(a.get_keywords() if isinstance(a, Gio.DesktopAppInfo) else [])]).lower())
                     for a in installed_apps()]

        self.listbox = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE, can_focus=False)
        self.listbox.connect("row-activated", lambda _lb, row: self._accept(row))
        self.scroll = scroll = Gtk.ScrolledWindow(child=self.listbox, hscrollbar_policy=Gtk.PolicyType.NEVER,
                                    propagate_natural_height=True, max_content_height=360)
        # autohide=False keeps keyboard focus in the text view, so typing continues.
        self.popover = Gtk.Popover(child=scroll, autohide=False, has_arrow=False, can_focus=False,
                                   position=Gtk.PositionType.BOTTOM)
        self.popover.set_parent(view)
        view.connect("destroy", lambda *_: self.popover.unparent())

        self.buf.connect("changed", lambda *_: self.update())
        self.buf.connect("notify::cursor-position", lambda *_: self.update())
        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._on_key)
        view.add_controller(keys)
        focus = Gtk.EventControllerFocus()
        focus.connect("leave", lambda *_: GLib.timeout_add(150, self._hide_unless_focused))
        view.add_controller(focus)

    # -- where is the cursor? ---------------------------------------------------

    def _context(self):
        """(query, start_iter, end_iter) if the cursor is in a desktop: value, else None."""
        cursor = self.buf.get_iter_at_mark(self.buf.get_insert())
        line_start = cursor.copy()
        line_start.set_line_offset(0)
        m = self.VALUE.search(self.buf.get_text(line_start, cursor, False))
        if not m:
            return None
        start = cursor.copy()
        start.backward_chars(len(m.group(2)))
        end = cursor.copy()
        while not end.ends_line() and end.get_char() not in ",}\"'":
            end.forward_char()
        return m.group(2).strip(), start, end

    def update(self):
        ctx = self._context() if self.view.has_focus() else None
        if ctx is None:
            self.popover.popdown()
            return
        query = ctx[0].lower()
        words = query.split()
        hits = [a for a, hay in self.apps if all(w in hay for w in words)]
        # Names that start with what you typed come first.
        hits.sort(key=lambda a: (not (a.get_display_name() or "").lower().startswith(query),
                                 (a.get_display_name() or "").lower()))
        if not hits or (len(hits) == 1 and app_id(hits[0]).lower() == query):
            self.popover.popdown()  # nothing to offer, or already exactly an app id
            return
        self.listbox.remove_all()
        for app in hits[:self.MAX_ROWS]:
            self.listbox.append(self._row(app))
        self.listbox.select_row(self.listbox.get_row_at_index(0))

        # Drop down from the current line, as wide as the text box (at least 520px).
        rect = self.view.get_iter_location(ctx[1])
        _x, y = self.view.buffer_to_window_coords(Gtk.TextWindowType.WIDGET, rect.x, rect.y)
        width = max(self.view.get_width(), 520)
        self.popover.set_size_request(width, -1)
        target = Gdk.Rectangle()
        target.x, target.y, target.width, target.height = 0, y, self.view.get_width(), rect.height
        self.popover.set_pointing_to(target)
        self.popover.popup()

    @staticmethod
    def _row(app) -> Gtk.ListBoxRow:
        icon = Gtk.Image(pixel_size=24)
        if app.get_icon():
            icon.set_from_gicon(app.get_icon())
        else:
            icon.set_from_icon_name("application-x-executable")
        name = Gtk.Label(label=app.get_display_name() or app_id(app), xalign=0, hexpand=True,
                         ellipsize=3)  # Pango.EllipsizeMode.END
        ident = Gtk.Label(label=app_id(app), xalign=1, css_classes=["dim-label", "caption"],
                          ellipsize=1, max_width_chars=48)  # START: keep the distinctive end
        box = Gtk.Box(spacing=8, margin_top=4, margin_bottom=4, margin_start=6, margin_end=6)
        for w in (icon, name, ident):
            box.append(w)
        row = Gtk.ListBoxRow(child=box, can_focus=False)
        row.app = app
        return row

    # -- keys and choosing ------------------------------------------------------

    def _on_key(self, _ctrl, keyval, _code, _state):
        if not self.popover.get_visible():
            return False
        row = self.listbox.get_selected_row()
        if keyval in (Gdk.KEY_Down, Gdk.KEY_Up):
            i = (row.get_index() if row else -1) + (1 if keyval == Gdk.KEY_Down else -1)
            nxt = self.listbox.get_row_at_index(max(i, 0))
            if nxt:
                self.listbox.select_row(nxt)
                ok, bounds = nxt.compute_bounds(self.listbox)
                if ok:  # keep the highlighted row scrolled into view
                    self.scroll.get_vadjustment().clamp_page(bounds.get_y(),
                                                             bounds.get_y() + bounds.get_height())
            return True
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter, Gdk.KEY_Tab, Gdk.KEY_ISO_Left_Tab) and row:
            self._accept(row)
            return True
        if keyval == Gdk.KEY_Escape:
            self.popover.popdown()
            return True
        return False

    def _accept(self, row):
        ctx = self._context()
        if ctx is None:
            return
        _query, start, end = ctx
        value = app_id(row.app)
        if not re.fullmatch(r"[A-Za-z0-9._-]+", value):
            value = '"' + value + '"'
        self.buf.begin_user_action()
        self.buf.delete(start, end)
        self.buf.insert_at_cursor(value)
        self.buf.end_user_action()
        self.popover.popdown()
        self.view.grab_focus()

    def _hide_unless_focused(self):
        if not self.view.has_focus():
            self.popover.popdown()
        return False


class Editor(Adw.Window):
    """Add/edit one automation. Trigger options and actions are small YAML snippets,
    with templates from each plugin's EXAMPLE, so any plugin works without GUI code."""

    def __init__(self, parent: "MainWindow", index: int | None):
        super().__init__(transient_for=parent, modal=True, default_width=640, default_height=720,
                         title="Edit automation" if index is not None else "New automation")
        self.parent_win, self.index, self.registry = parent, index, parent.registry
        item = dict(parent.data[index]) if index is not None else {
            "name": "", "enabled": True, "trigger": {"type": "login"},
            "actions": [{"type": "notify", **self.registry.actions["notify"].EXAMPLE}]
            if "notify" in self.registry.actions else []}
        trigger = dict(item.get("trigger") or {})
        self.extra = {k: v for k, v in item.items()
                      if k not in ("name", "enabled", "trigger", "actions")}  # keep description etc.

        header = Adw.HeaderBar(show_end_title_buttons=False, show_start_title_buttons=False)
        cancel = Gtk.Button(label="Cancel")
        cancel.connect("clicked", lambda *_: self.close())
        save = Gtk.Button(label="Save", css_classes=["suggested-action"])
        save.connect("clicked", self.on_save)
        header.pack_start(cancel)
        header.pack_end(save)

        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=12,
                       margin_bottom=12, margin_start=12, margin_end=12)
        basics = Adw.PreferencesGroup()
        self.name_row = Adw.EntryRow(title="Name", text=item.get("name", ""))
        basics.add(self.name_row)
        self.enabled = Gtk.Switch(active=item.get("enabled", True), valign=Gtk.Align.CENTER)
        row = Adw.ActionRow(title="Enabled")
        row.add_suffix(self.enabled)
        row.set_activatable_widget(self.enabled)
        basics.add(row)

        # Trigger type picker + YAML for its options.
        self.trigger_types = sorted(self.registry.triggers)
        self.trigger_row = Adw.ComboRow(title="When", model=Gtk.StringList.new(self.trigger_types))
        current_type = trigger.pop("type", "login")
        if current_type in self.trigger_types:
            self.trigger_row.set_selected(self.trigger_types.index(current_type))
        basics.add(self.trigger_row)
        page.append(basics)

        self.trigger_help = Gtk.Label(xalign=0, wrap=True, css_classes=["dim-label", "caption"])
        page.append(Gtk.Label(label="Trigger options (YAML)", xalign=0, css_classes=["heading"]))
        page.append(self.trigger_help)
        tscroll, self.trigger_buf = _text_view(_dump(trigger))
        tscroll.set_min_content_height(80)
        page.append(tscroll)
        self.trigger_row.connect("notify::selected", self.on_trigger_type)
        self._last_template = None
        self._update_trigger_help()

        # Actions as a YAML list, with an "add action" template menu.
        bar = Gtk.Box(spacing=6)
        bar.append(Gtk.Label(label="Then do (YAML list of actions)", xalign=0, hexpand=True,
                             css_classes=["heading"]))
        menu = Gio.Menu()
        for name in sorted(self.registry.actions):
            menu.append(name, f"editor.add-action('{name}')")
        add_btn = Gtk.MenuButton(label="Add action", menu_model=menu)
        bar.append(add_btn)
        act = Gio.SimpleAction.new("add-action", GLib.VariantType.new("s"))
        act.connect("activate", self.on_add_action)
        group = Gio.SimpleActionGroup()
        group.add_action(act)
        self.insert_action_group("editor", group)
        page.append(bar)
        ascroll, self.actions_buf = _text_view(_dump(item.get("actions") or []))
        page.append(ascroll)
        page.append(Gtk.Label(label="Tip: type after desktop: to search installed apps "
                              "(↑/↓, Enter to pick).", xalign=0, css_classes=["dim-label", "caption"]))
        self.completion = AppCompletion(ascroll.get_child())

        self.error_label = Gtk.Label(xalign=0, wrap=True, selectable=True, css_classes=["error"])
        page.append(self.error_label)

        view = Adw.ToolbarView(content=Gtk.ScrolledWindow(child=page))
        view.add_top_bar(header)
        self.set_content(view)

    def _selected_type(self) -> str:
        return self.trigger_types[self.trigger_row.get_selected()]

    def _update_trigger_help(self):
        cls = self.registry.triggers[self._selected_type()]
        opts = ", ".join(f"{k}{'*' if f.required else ''}" for k, f in cls.FIELDS.items()) or "none"
        self.trigger_help.set_label(f"{cls.DESCRIPTION}  Runs in: {cls.DEFAULT_SCOPE} daemon "
                                    f"(can be: {', '.join(sorted(cls.SCOPES))}; set with scope:).  "
                                    f"Options: {opts}")

    def on_trigger_type(self, *_):
        cls = self.registry.triggers[self._selected_type()]
        text = _buffer_text(self.trigger_buf).strip()
        # Replace the options with the new type's example unless the user typed their own.
        if not text or text == self._last_template:
            self._last_template = _dump(cls.EXAMPLE).strip()
            self.trigger_buf.set_text(self._last_template)
        self._update_trigger_help()

    def on_add_action(self, _action, param):
        name = param.get_string()
        text = _buffer_text(self.actions_buf).rstrip()
        text = text + "\n" if text else ""
        if name == "launch":
            # Leave the app blank with the cursor on it, so the app list pops up.
            self.actions_buf.set_text(text + "- type: launch\n  desktop: ")
            self.actions_buf.place_cursor(self.actions_buf.get_end_iter())
            view = self.completion.view
            view.grab_focus()
            GLib.idle_add(lambda: (self.completion.update(), False)[1])
            return
        snippet = _dump([{"type": name, **self.registry.actions[name].EXAMPLE}])
        self.actions_buf.set_text(text + snippet)

    def on_save(self, *_):
        try:
            topts = yaml.safe_load(_buffer_text(self.trigger_buf)) or {}
            actions = yaml.safe_load(_buffer_text(self.actions_buf)) or []
        except yaml.YAMLError as e:
            self.error_label.set_label(f"YAML error: {e}")
            return
        if not isinstance(topts, dict):
            self.error_label.set_label("Trigger options must be 'key: value' lines.")
            return
        item = {"name": self.name_row.get_text().strip(), "enabled": self.enabled.get_active(),
                "trigger": {"type": self._selected_type(), **topts}, "actions": actions, **self.extra}
        data = list(self.parent_win.data)
        if self.index is None:
            data.append(item)
        else:
            data[self.index] = item
        # Validate the whole file, but only block on errors in *this* automation.
        result = config.validate(data, self.registry, source="automation")
        pos = len(data) - 1 if self.index is None else self.index
        mine = [e for e in result.errors if re.search(rf"automation #{pos + 1}\b", e)]
        if mine:
            self.error_label.set_label("\n".join(e.split(": ", 1)[-1] for e in mine))
            return
        self.parent_win.save(data)
        self.close()


class ExternalPage(Gtk.Box):
    """Startup items managed by other tools: whether they ran, and on/off + run controls."""

    def __init__(self, window):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.window = window
        self.loaded = False
        self.expanded: dict[str, bool] = {}
        self.expanders: dict[str, Adw.ExpanderRow] = {}

        intro = Gtk.Label(wrap=True, xalign=0, hexpand=True, css_classes=["dim-label"], label=(
            "Apps and commands started automatically by GNOME Startup Applications, cron and "
            "systemd. Switch them on or off, or run them now. System-wide changes ask for "
            "your password."))
        bar = Gtk.Box(spacing=12)
        bar.append(intro)

        # All / User / System filter (linked toggle buttons, one active at a time).
        self.scope_filter = "all"
        self.items = []
        filt = Gtk.Box(css_classes=["linked"], valign=Gtk.Align.CENTER)
        first = None
        for key, label, tip in (("all", "All", "Everything"),
                                ("user", "User", "Only items for your account (start with your session)"),
                                ("system", "System", "Only system-wide items (start at boot, for all users)")):
            b = Gtk.ToggleButton(label=label, tooltip_text=tip, active=key == "all", group=first)
            first = first or b
            b.connect("toggled", self._on_filter, key)
            filt.append(b)
        self.filter_buttons = filt
        bar.append(filt)
        self.refresh_btn = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Scan again",
                                      valign=Gtk.Align.CENTER, css_classes=["flat"])
        self.refresh_btn.connect("clicked", lambda *_: self.load())
        bar.append(self.refresh_btn)

        self.content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        self.spinner = Gtk.Spinner(spinning=True, height_request=32, margin_top=24)
        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        inner.append(bar)
        inner.append(self.spinner)
        inner.append(self.content)
        clamp = Adw.Clamp(child=inner, maximum_size=1000, margin_top=12, margin_bottom=12,
                          margin_start=12, margin_end=12)
        self.append(Gtk.ScrolledWindow(child=clamp, vexpand=True))

    # ---- scanning ----------------------------------------------------------------

    def load(self):
        """Scan in a thread (systemctl/dpkg/journalctl take a moment), then fill the page."""
        self.loaded = True
        self.refresh_btn.set_sensitive(False)
        if not self.content.get_first_child():
            self.spinner.set_visible(True)
        for kind, exp in self.expanders.items():
            self.expanded[kind] = exp.get_expanded()

        def work():
            items = external.scan()
            GLib.idle_add(self._show, items)
        threading.Thread(target=work, daemon=True).start()

    def _on_filter(self, button, key):
        if button.get_active() and key != self.scope_filter:
            self.scope_filter = key
            for kind, exp in self.expanders.items():
                self.expanded[kind] = exp.get_expanded()
            self._render()

    def _show(self, items):
        self.spinner.set_visible(False)
        self.refresh_btn.set_sensitive(True)
        self.items = items
        self._render()
        return False

    def _render(self):
        self.booted = status.boot_time()
        items = [i for i in self.items if self.scope_filter in ("all", i.scope)]
        while (child := self.content.get_first_child()):
            self.content.remove(child)
        self.expanders = {}
        if not items and self.items:
            self.content.append(Adw.StatusPage(icon_name="edit-find-symbolic",
                                               title=f"No {self.scope_filter} items"))
            return False
        for kind, title in external.KINDS.items():
            group_items = [i for i in items if i.kind == kind]
            if not group_items:
                continue  # e.g. no user cron jobs: hide the section under "User"
            mine = [i for i in group_items if i.custom]
            packaged = [i for i in group_items if not i.custom]
            ran = sum(1 for i in group_items if i.run["state"] in ("running", "ok") and
                      (i.run["when"] or self.booted) >= self.booted)
            group = Adw.PreferencesGroup(
                title=title, description=f"{len(mine)} added by you or an installer, "
                                         f"{len(packaged)} from installed packages  ·  "
                                         f"{ran} of {len(group_items)} ran or running since boot")
            for item in mine:
                group.add(self._row(item))
            if not mine:
                group.add(Adw.ActionRow(title="Nothing added by you here", css_classes=["dim-label"]))
            if packaged:
                expander = Adw.ExpanderRow(title=f"{len(packaged)} from installed packages",
                                           subtitle="Part of Ubuntu, GNOME or your apps",
                                           expanded=self.expanded.get(kind, False))
                for item in packaged:
                    expander.add_row(self._row(item))
                group.add(expander)
                self.expanders[kind] = expander
            self.content.append(group)
        return False

    # ---- rows --------------------------------------------------------------------

    def _badge(self, item) -> Gtk.Box:
        run, booted = item.run, self.booted
        when = run.get("when")
        icon, text, cls = None, "", "dim-label"
        if run["state"] == "running":
            icon, cls = "media-record-symbolic", "success"
            text = f"Running since {MainWindow._when(when)}" if when else "Running"
        elif run["state"] in ("ok", "error") and when and when < booted:
            icon, text = "media-playback-pause-symbolic", "Not run this boot"
        elif run["state"] == "ok":
            icon, cls = "emblem-ok-symbolic", "success"
            text = f"Ran {MainWindow._when(when)}" if when else "Ran"
        elif run["state"] == "error":
            icon, cls = "dialog-error-symbolic", "error"
            text = f"Failed {MainWindow._when(when)}" if when else "Failed"
        elif run["state"] == "stopped" and item.kind == "service":
            icon = "media-playback-stop-symbolic"
            text = (f"Stopped {MainWindow._when(when)}" if when and when >= booted else "Stopped")
        elif run["state"] == "stopped":
            icon, text = "media-playback-stop-symbolic", "Not running"
        elif run["state"] == "never":
            icon, text = "content-loading-symbolic", "Not run this boot"
        box = Gtk.Box(spacing=6, valign=Gtk.Align.CENTER, margin_end=4)
        if icon:
            box.append(Gtk.Image(icon_name=icon, css_classes=[cls]))
            box.append(Gtk.Label(label=text, css_classes=["caption", cls]))
        tip = [text or "No run information"]
        if when:
            tip.append(GLib.DateTime.new_from_unix_local(int(when)).format("%a %d %b %Y, %H:%M:%S"))
        if run.get("detail"):
            tip.append(run["detail"])
        box.set_tooltip_text("\n".join(tip))
        return box

    def _row(self, item) -> Adw.ActionRow:
        subtitle = f"{item.when}  ·  {item.command or (item.notes[0] if item.notes else '(no command)')}"
        row = Adw.ActionRow(title=GLib.markup_escape_text(item.name),
                            subtitle=GLib.markup_escape_text(subtitle), subtitle_lines=2)
        tip = [f"{item.scope} · {'on' if item.enabled else 'off'}"] + item.notes
        if item.path:
            tip.append(item.path)
        row.set_tooltip_text("\n".join(tip))

        row.add_suffix(self._badge(item))
        if any("broken" in n for n in item.notes):
            row.add_suffix(Gtk.Image(icon_name="dialog-warning-symbolic", css_classes=["warning"],
                                     tooltip_text=item.notes[0], valign=Gtk.Align.CENTER))
        row.add_suffix(Gtk.Label(label=item.scope, css_classes=["caption", "dim-label"],
                                 valign=Gtk.Align.CENTER, width_chars=6))

        def button(icon, tip_text, action):
            b = Gtk.Button(icon_name=icon, tooltip_text=tip_text, valign=Gtk.Align.CENTER,
                           css_classes=["flat"])
            b.connect("clicked", lambda *_: self._act(item, action))
            row.add_suffix(b)

        if item.can_stop:
            button("media-playback-stop-symbolic", "Stop it now", "stop")
        if item.can_run:
            button("media-playback-start-symbolic",
                   "Start its service now" if item.kind == "timer" else "Run it now", "run")
        if item.path and os.path.exists(item.path) and os.access(item.path, os.R_OK):
            b = Gtk.Button(icon_name="document-open-symbolic", tooltip_text=f"Open {item.path}",
                           valign=Gtk.Align.CENTER, css_classes=["flat"])
            b.connect("clicked", lambda *_: Gio.AppInfo.launch_default_for_uri(
                Gio.File.new_for_path(item.path).get_uri(), None))
            row.add_suffix(b)

        switch = Gtk.Switch(active=item.enabled, valign=Gtk.Align.CENTER, sensitive=item.can_toggle,
                            tooltip_text=("Start automatically" if item.can_toggle else
                                          "Can't be changed here: " + (
                                              "part of the GNOME session" if item.critical else
                                              "system cron files need root (sudo editor)"
                                              if item.kind == "cron" else "not available")))
        switch.connect("state-set", self._on_switch, item)
        row.add_suffix(switch)
        return row

    # ---- actions -------------------------------------------------------------------

    def _on_switch(self, switch, state, item):
        """Let the switch move only once the change really happened."""
        if state == item.enabled:
            return False
        if not state and not item.custom:
            dialog = Adw.MessageDialog(
                transient_for=self.window, heading=f"Switch off “{item.name}”?",
                body=("This was installed by a package (Ubuntu, GNOME or one of your apps). "
                      "Switching it off can stop a feature from working. You can switch it "
                      "back on here at any time."))
            dialog.add_response("cancel", "Cancel")
            dialog.add_response("off", "Switch off")
            dialog.set_response_appearance("off", Adw.ResponseAppearance.DESTRUCTIVE)

            def done(_d, response):
                if response == "off":
                    self._act(item, "off", switch)
                else:
                    switch.set_active(item.enabled)
            dialog.connect("response", done)
            dialog.present()
        else:
            self._act(item, "on" if state else "off", switch)
        return True  # we set the final state ourselves

    def _act(self, item, action, switch=None):
        if switch is not None:
            switch.set_sensitive(False)
        if item.scope == "system" and item.kind in ("service", "timer"):
            self.window.toast("Waiting for permission…")

        def work():
            try:
                msg, ok = external.control(item, action), True
            except external.ControlError as e:
                msg, ok = str(e), False
            GLib.idle_add(finish, msg, ok)

        def finish(msg, ok):
            if switch is not None:
                switch.set_sensitive(True)
                if ok:
                    item.enabled = action == "on"
                    switch.set_state(item.enabled)
                else:
                    switch.set_active(item.enabled)
                    switch.set_state(item.enabled)
            self.window.toast(msg if ok else f"Couldn't do that: {msg}")
            GLib.timeout_add(1200, lambda: (self.load(), False)[1])  # show the new status
            return False
        threading.Thread(target=work, daemon=True).start()


class MainWindow(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="BootDeck", default_width=900, default_height=640)
        # BOOTDECK_CONFIG lets you point the editor at another file (handy for testing).
        self.path = Path(os.environ.get("BOOTDECK_CONFIG") or config.default_path())
        self.registry = load_plugins(plugin_dirs("user", Path.home()))
        self.data: list = []
        self.errors: list[str] = []
        self.badges: dict = {}

        header = Adw.HeaderBar()
        self.stack = Adw.ViewStack()
        header.set_title_widget(Adw.ViewSwitcher(stack=self.stack, policy=Adw.ViewSwitcherPolicy.WIDE))
        add = Gtk.Button(icon_name="list-add-symbolic", tooltip_text="New automation")
        self.add_btn = add
        add.connect("clicked", lambda *_: Editor(self, None).present())
        header.pack_start(add)
        menu = Gio.Menu()
        menu.append("Open YAML file", "win.open-file")
        menu.append("Show logs", "win.logs")
        menu.append("Reload", "win.reload")
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu))
        for name, cb in (("open-file", self.on_open_file), ("logs", self.on_logs),
                         ("reload", lambda *_: self.reload())):
            a = Gio.SimpleAction.new(name, None)
            a.connect("activate", cb)
            self.add_action(a)

        self.banner = Adw.Banner(button_label="Details")
        self.banner.connect("button-clicked", self.on_error_details)
        self.group = Adw.PreferencesGroup()
        self.status = Gtk.Label(xalign=0, css_classes=["dim-label", "caption"],
                                margin_start=12, margin_bottom=8, margin_top=4)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.append(self.banner)
        clamp = Adw.Clamp(child=self.group, maximum_size=900, margin_top=12, margin_bottom=12,
                          margin_start=12, margin_end=12)
        box.append(Gtk.ScrolledWindow(child=clamp, vexpand=True))
        box.append(self.status)
        self.stack.add_titled_with_icon(box, "automations", "Automations", "system-run-symbolic")
        self.external_page = ExternalPage(self)
        self.stack.add_titled_with_icon(self.external_page, "external", "Elsewhere on this system",
                                        "view-list-symbolic")
        self.stack.connect("notify::visible-child-name", self._on_page)
        self.toasts = Adw.ToastOverlay(child=self.stack)
        view = Adw.ToolbarView(content=self.toasts)
        view.add_top_bar(header)
        self.set_content(view)

        # Follow edits made elsewhere (a text editor, another GUI window).
        self.monitor = Gio.File.new_for_path(str(self.path)).monitor_file(Gio.FileMonitorFlags.NONE, None)
        self._reload_pending = False
        self.monitor.connect("changed", self._on_file_changed)
        self.reload()
        self.update_status()
        GLib.timeout_add_seconds(5, self.update_status)
        GLib.timeout_add_seconds(2, self.refresh_runs)

    # ---- data ----------------------------------------------------------------

    def _on_page(self, *_):
        on_external = self.stack.get_visible_child_name() == "external"
        self.add_btn.set_visible(not on_external)  # "+" only makes sense for automations
        if on_external and not self.external_page.loaded:
            self.external_page.load()

    def _on_file_changed(self, *_):
        # One save produces several events; reload once they settle.
        if not self._reload_pending:
            self._reload_pending = True
            GLib.timeout_add(300, self._reload_once)

    def _reload_once(self):
        self._reload_pending = False
        self.reload()
        return False

    def reload(self):
        self.errors = []
        try:
            text = config.read_text(self.path) if self.path.exists() else ""
            data, lines = config.parse(text, self.path.name)
            result = config.validate(data, self.registry, lines, self.path.name)
            self.data, self.errors = data, result.errors
            self.valid = {a.name: a for a in result.automations}
        except config.ConfigError as e:
            self.data, self.valid, self.errors = [], {}, [str(e)]
        self.banner.set_title(f"{len(self.errors)} problem(s) in {self.path.name}; "
                              "those automations are not running")
        self.banner.set_revealed(bool(self.errors))
        self.rebuild()

    def save(self, data: list):
        try:
            config.save(self.path, data)
        except OSError as e:
            self.toast(f"Could not save: {e}")
            return
        self.reload()
        self.toast("Saved. The daemons reload it within a few seconds.")

    def toast(self, text: str):
        self.toasts.add_toast(Adw.Toast(title=text, timeout=4))

    # ---- list ----------------------------------------------------------------

    def rebuild(self):
        parent = self.group.get_parent()
        new = Adw.PreferencesGroup(title="Automations",
                                   description=_tilde(self.path) if self.data else
                                   "No automations yet. Click + to add one.")
        self.badges = {}
        for i, item in enumerate(self.data):
            new.add(self._row(i, item))
        parent.set_child(new)
        self.group = new
        self.refresh_runs()

    def refresh_runs(self):
        """Update every row's badge from the daemons' run history."""
        runs = status.merged(USER, Path.home())
        booted = status.boot_time()
        for name, badge in self.badges.items():
            self._set_badge(badge, runs.get(name), booted)
        return True

    @staticmethod
    def _when(ts: float) -> str:
        t = GLib.DateTime.new_from_unix_local(int(ts))
        today = GLib.DateTime.new_now_local()
        same_day = (t.get_year(), t.get_day_of_year()) == (today.get_year(), today.get_day_of_year())
        return t.format("%H:%M" if same_day else "%b %-d, %H:%M")

    def _set_badge(self, badge, run: dict | None, booted: float):
        for cls in ("success", "error", "dim-label"):
            badge.label.remove_css_class(cls)
            badge.icon.remove_css_class(cls)
        badge.spinner.set_visible(False)
        badge.spinner.stop()
        badge.icon.set_visible(True)

        if not run or not run.get("started"):
            badge.icon.set_from_icon_name("content-loading-symbolic")
            badge.label.set_label("Never run")
            badge.label.add_css_class("dim-label")
            badge.icon.add_css_class("dim-label")
            badge.set_tooltip_text("No record of this automation running yet.")
            return

        started, state = run["started"], run.get("state")
        how = "run by hand" if run.get("manual") else f"triggered by {run.get('trigger', '?')}"
        tip = [f"Last {'started' if state == 'running' else 'run'}: {self._when(started)} ({how}, "
               f"{run.get('scope', '?')} daemon)"]
        if run.get("finished") and state != "running":
            tip.append(f"Took {max(run['finished'] - started, 0):.1f}s")
        if run.get("error"):
            tip.append(f"Error: {run['error']}")

        if state == "running":
            badge.icon.set_visible(False)
            badge.spinner.set_visible(True)
            badge.spinner.start()
            badge.label.set_label("Running…")
        elif started < booted:
            # Ran before this boot, so not since: say that plainly.
            badge.icon.set_from_icon_name("media-playback-pause-symbolic")
            badge.label.set_label("Not run this boot")
            badge.label.add_css_class("dim-label")
            badge.icon.add_css_class("dim-label")
            tip.insert(0, f"Previous result: {'OK' if state == 'ok' else 'failed'}")
        elif state == "ok":
            badge.icon.set_from_icon_name("emblem-ok-symbolic")
            badge.label.set_label(f"Ran {self._when(started)}")
            badge.icon.add_css_class("success")
            badge.label.add_css_class("success")
        else:
            badge.icon.set_from_icon_name("dialog-error-symbolic")
            badge.label.set_label(f"Failed {self._when(started)}")
            badge.icon.add_css_class("error")
            badge.label.add_css_class("error")
        badge.set_tooltip_text("\n".join(tip))

    def _row(self, i: int, item) -> Adw.ActionRow:
        if not isinstance(item, dict):
            return Adw.ActionRow(title=f"#{i + 1} (not a valid automation; fix it in the YAML file)")
        name = str(item.get("name") or f"#{i + 1}")
        valid = self.valid.get(item.get("name"))
        actions = ", ".join(str(a.get("type")) for a in item.get("actions") or [] if isinstance(a, dict))
        trig = item.get("trigger") if isinstance(item.get("trigger"), dict) else {}
        subtitle = f"{describe_trigger(trig)}  →  {actions or 'no actions'}"
        subtitle += f"   ·   {valid.scope} daemon" if valid else "   ·   ⚠ invalid, not running"
        row = Adw.ActionRow(title=GLib.markup_escape_text(name), subtitle=GLib.markup_escape_text(subtitle))

        # "Has it run?" badge, refreshed every few seconds by refresh_runs().
        badge = Gtk.Box(spacing=6, valign=Gtk.Align.CENTER, margin_end=6)
        badge.icon = Gtk.Image()
        badge.spinner = Gtk.Spinner(visible=False)
        badge.label = Gtk.Label(css_classes=["caption"])
        for w in (badge.icon, badge.spinner, badge.label):
            badge.append(w)
        row.add_suffix(badge)
        self.badges[name] = badge

        switch = Gtk.Switch(active=item.get("enabled", True) is not False, valign=Gtk.Align.CENTER,
                            tooltip_text="Enabled")
        switch.connect("notify::active", self.on_toggle, i)
        buttons = [("media-playback-start-symbolic", "Run now (ignores the trigger)", self.on_run),
                   ("document-edit-symbolic", "Edit", lambda _b, idx: Editor(self, idx).present()),
                   ("user-trash-symbolic", "Delete", self.on_delete)]
        for icon, tip, cb in buttons:
            b = Gtk.Button(icon_name=icon, tooltip_text=tip, valign=Gtk.Align.CENTER, css_classes=["flat"])
            b.connect("clicked", cb, i)
            if cb == self.on_run and not valid:
                b.set_sensitive(False)
            row.add_suffix(b)
        row.add_suffix(switch)
        return row

    def on_toggle(self, switch, _pspec, i):
        if self.data[i].get("enabled", True) == switch.get_active():
            return
        data = list(self.data)
        data[i] = {**data[i], "enabled": switch.get_active()}
        self.save(data)

    def on_delete(self, _button, i):
        name = self.data[i].get("name", f"#{i + 1}")
        dialog = Adw.MessageDialog(transient_for=self, heading=f"Delete “{name}”?",
                                   body="It is removed from automations.yaml. This can't be undone here.")
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("delete", "Delete")
        dialog.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)

        def done(_d, response):
            if response == "delete":
                self.save([x for j, x in enumerate(self.data) if j != i])
        dialog.connect("response", done)
        dialog.present()

    def on_run(self, _button, i):
        name = self.data[i]["name"]
        self.toast(f"Running “{name}”…")
        proc = Gio.Subprocess.new([sys.executable, "-I", str(ROOT / "bin/bootdeck"), "run", name],
                                  Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_MERGE)

        def finished(p, res):
            _ok, out, _err = p.communicate_utf8_finish(res)
            if p.get_exit_status() == 0:
                self.toast(f"“{name}” ran OK")
            else:
                last = [l for l in (out or "").splitlines() if "ERROR" in l or "error" in l]
                self.toast(f"“{name}” failed: {(last[-1] if last else 'see Show logs')[-160:]}")
        proc.communicate_utf8_async(None, None, finished)

    # ---- menus ---------------------------------------------------------------

    def on_open_file(self, *_):
        if not self.path.exists():
            config.save(self.path, [])
        Gio.AppInfo.launch_default_for_uri(self.path.as_uri(), None)

    def _text_dialog(self, title: str, text: str):
        win = Adw.Window(transient_for=self, modal=True, title=title, default_width=900, default_height=600)
        scroll, _buf = _text_view(text)
        scroll.get_child().set_editable(False)
        view = Adw.ToolbarView(content=scroll)
        view.add_top_bar(Adw.HeaderBar())
        win.set_content(view)
        win.present()

    def on_error_details(self, *_):
        self._text_dialog("Config problems", "\n\n".join(self.errors))

    def on_logs(self, *_):
        out = []
        for label, cmd in (("System daemon (boot jobs)",
                            ["journalctl", "-u", f"bootdeck-system@{USER}", "-b", "-n", "150", "--no-pager"]),
                           ("User daemon (login jobs)",
                            ["journalctl", "--user", "-u", "bootdeck", "-b", "-n", "150", "--no-pager"])):
            r = subprocess.run(cmd, capture_output=True, text=True)
            out.append(f"===== {label}: {' '.join(cmd)}\n{r.stdout or r.stderr}")
        self._text_dialog("BootDeck logs (this boot)", "\n".join(out))

    def update_status(self):
        def state(cmd):
            try:
                return subprocess.run(cmd, capture_output=True, text=True, timeout=3).stdout.strip() or "unknown"
            except (OSError, subprocess.TimeoutExpired):
                return "unknown"
        s = state(["systemctl", "is-active", f"bootdeck-system@{USER}.service"])
        u = state(["systemctl", "--user", "is-active", "bootdeck.service"])
        self.status.set_label(f"System daemon (boot): {s}    User daemon (login): {u}    "
                              "Closing this window doesn't stop them.")
        return True


class App(Adw.Application):
    def __init__(self):
        super().__init__(application_id="io.github.bootdeck.BootDeck", flags=Gio.ApplicationFlags.DEFAULT_FLAGS)

    def do_activate(self):
        win = self.get_active_window() or MainWindow(self)
        win.present()


def main() -> int:
    return App().run(sys.argv[:1])
