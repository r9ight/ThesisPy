import concurrent.futures
import cv2
import ipaddress
import json
import math
import os
import queue
import re
import socket
import ssl
import subprocess
import sys
import threading
import time
import uuid
import numpy as np
import tkinter as tk
import xml.etree.ElementTree as ET
from tkinter import font as tkfont
from tkinter import messagebox, ttk
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen


DEFAULT_RTSP = "rtsp://admin:@192.168.0.234:554/Preview_01_main"
DEFAULT_CONFIG_BASENAME = "config_full"
MAX_DISPLAY_WIDTH = 1280
UI_BAR_HEIGHT = 112
BUTTON_HEIGHT = 44
BUTTON_GAP = 12
TOAST_DURATION_SECONDS = 3.0
REQUIRED_HOMOGRAPHY_POINTS = 4
EARTH_RADIUS_METERS = 6378137.0
LAN_SCAN_TIMEOUT_SECONDS = 0.18
LAN_SCAN_WORKERS = 72
COMMON_CAMERA_PORTS = (554, 8000, 80, 443, 9000)
RTSP_OPEN_TIMEOUT_MSEC = 5000
RTSP_READ_TIMEOUT_MSEC = 5000
SCAN_ACTIVITY_TIMEOUT_SECONDS = 30
CONNECT_ACTIVITY_TIMEOUT_SECONDS = 15
VIEWPORT_SCREEN_MARGIN = 140
SCROLL_STEP = 120
SCROLLBAR_WIDTH = 12


def hex_to_bgr(value):
    value = value.lstrip("#")
    return tuple(int(value[index:index + 2], 16) for index in (4, 2, 0))


COLOR_CANVAS_BG = hex_to_bgr("0B1220")
COLOR_SURFACE = hex_to_bgr("111827")
COLOR_SURFACE_ALT = hex_to_bgr("1F2937")
COLOR_BORDER = hex_to_bgr("334155")
COLOR_TEXT = hex_to_bgr("F8FAFC")
COLOR_TEXT_MUTED = hex_to_bgr("94A3B8")
COLOR_CALIBRATION_FILL = hex_to_bgr("164E63")
COLOR_CALIBRATION_BORDER = hex_to_bgr("38BDF8")
COLOR_READY = hex_to_bgr("14B8A6")
COLOR_READY_FILL = hex_to_bgr("115E59")
COLOR_PREVIEW = hex_to_bgr("F59E0B")
COLOR_PREVIEW_FILL = hex_to_bgr("78350F")
COLOR_SUCCESS = hex_to_bgr("10B981")
COLOR_DANGER = hex_to_bgr("EF4444")
COLOR_WARNING = hex_to_bgr("F59E0B")
COLOR_SHADOW = (0, 0, 0)

TK_BG = "#0B1220"
TK_CARD = "#111827"
TK_FIELD = "#0F172A"
TK_BORDER = "#334155"
TK_TEXT = "#F8FAFC"
TK_MUTED = "#94A3B8"
TK_ACCENT = "#14B8A6"
TK_ACCENT_HOVER = "#0F766E"
TK_SECONDARY = "#1F2937"
TK_SECONDARY_HOVER = "#334155"

os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = "rtsp_transport;tcp"


def get_app_base_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


class IntegratedConfigurator:
    def __init__(self, root=None):
        self.root = root if root is not None else tk.Tk()
        self.owns_root = root is None
        self.cancelled = False
        if self.owns_root:
            self.root.withdraw()
        self.configure_tk_theme()

        connection = self.show_connection_dialog()
        if not connection:
            self.cancelled = True
            if self.owns_root:
                self.root.destroy()
                sys.exit()
            return

        self.cap = connection["cap"]
        self.rtsp_url = connection["rtsp_url"]
        self.connection_method = connection["method"]
        self.connection_meta = connection["meta"]
        self.config_file_path = self.build_config_file_path(self.connection_meta.get("display_name"))

        first_frame = connection["frame"]
        self.native_h, self.native_w = first_frame.shape[:2]
        self.scale_factor = min(1.0, MAX_DISPLAY_WIDTH / self.native_w)
        self.gui_w = int(self.native_w * self.scale_factor)
        self.gui_h = int(self.native_h * self.scale_factor)
        _, _, _, work_h = self.get_work_area()
        available_viewport_h = max(320, work_h - 32)
        self.viewport_h = min(self.gui_h + UI_BAR_HEIGHT, available_viewport_h)

        self.latest_frame = first_frame.copy()
        self.calibration_points = []
        self.homography_matrix = None
        self.inverse_homography_matrix = None
        self.geo_origin = None
        self.preview_projection = None
        self.roi_points = []
        self.roi_edit_mode = False
        self.running = True
        self.window_name = "Wavetech Homography Configurator"
        self.toast_message = ""
        self.toast_until = 0.0
        self.toast_color = COLOR_CALIBRATION_BORDER
        self.shutdown_requested = False
        self.scroll_offset_y = 0
        self.scrollbar_dragging = False
        self.scrollbar_drag_start_y = 0
        self.scrollbar_drag_start_offset = 0

        self.release_capture()
        self.update_layout()
        self.show_toast("Snapshot captured. Click anchor P1 on the waterline to begin.", COLOR_CALIBRATION_BORDER)

    def configure_tk_theme(self):
        available_families = set(tkfont.families(self.root))
        default_family = tkfont.nametofont("TkDefaultFont").cget("family")
        font_family = "Segoe UI" if "Segoe UI" in available_families else default_family

        self.font_body = tkfont.Font(self.root, family=font_family, size=10)
        self.font_body_small = tkfont.Font(self.root, family=font_family, size=9)
        self.font_body_bold = tkfont.Font(self.root, family=font_family, size=10, weight="bold")
        self.font_title = tkfont.Font(self.root, family=font_family, size=18, weight="bold")
        self.font_dialog_title = tkfont.Font(self.root, family=font_family, size=14, weight="bold")

        self.root.option_add("*Font", self.font_body)
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass

        style.configure("App.TFrame", background=TK_BG)
        style.configure("Card.TFrame", background=TK_CARD)
        style.configure("Treeview", background=TK_FIELD, fieldbackground=TK_FIELD, foreground=TK_TEXT, rowheight=28, bordercolor=TK_BORDER)
        style.configure("Treeview.Heading", background=TK_SECONDARY, foreground=TK_TEXT, font=self.font_body_bold)
        style.map("Treeview", background=[("selected", TK_ACCENT_HOVER)], foreground=[("selected", TK_TEXT)])
        style.configure("Title.TLabel", background=TK_CARD, foreground=TK_TEXT, font=self.font_title)
        style.configure("DialogTitle.TLabel", background=TK_CARD, foreground=TK_TEXT, font=self.font_dialog_title)
        style.configure("Body.TLabel", background=TK_CARD, foreground=TK_MUTED, font=self.font_body)
        style.configure("FieldLabel.TLabel", background=TK_CARD, foreground=TK_TEXT, font=self.font_body_bold)
        style.configure("Hint.TLabel", background=TK_CARD, foreground=TK_MUTED, font=self.font_body_small)
        style.configure("Primary.TButton", background=TK_ACCENT, foreground=TK_TEXT, padding=(16, 10), font=self.font_body_bold, borderwidth=0)
        style.map("Primary.TButton", background=[("active", TK_ACCENT_HOVER)])
        style.configure("Secondary.TButton", background=TK_SECONDARY, foreground=TK_TEXT, padding=(16, 10), font=self.font_body_bold, borderwidth=0)
        style.map("Secondary.TButton", background=[("active", TK_SECONDARY_HOVER)])

    def create_text_entry(self, parent, variable, show=""):
        entry = tk.Entry(
            parent,
            textvariable=variable,
            show=show,
            bg=TK_FIELD,
            fg=TK_TEXT,
            insertbackground=TK_TEXT,
            relief="flat",
            bd=0,
            highlightthickness=1,
            highlightbackground=TK_BORDER,
            highlightcolor=TK_ACCENT,
            font=self.font_body,
        )
        entry.pack(fill="x", ipady=9, pady=(6, 0))
        return entry

    def build_labeled_entry(self, parent, label_text, variable, show=""):
        wrapper = ttk.Frame(parent, style="Card.TFrame")
        wrapper.pack(fill="x", pady=(0, 12))
        ttk.Label(wrapper, text=label_text, style="FieldLabel.TLabel").pack(anchor="w")
        return self.create_text_entry(wrapper, variable, show=show)

    def get_work_area(self):
        try:
            if sys.platform.startswith("win"):
                import ctypes
                from ctypes import wintypes

                spi_get_work_area = 48
                rect = wintypes.RECT()
                if ctypes.windll.user32.SystemParametersInfoW(spi_get_work_area, 0, ctypes.byref(rect), 0):
                    return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top
        except Exception:
            pass

        return 0, 0, self.root.winfo_screenwidth(), self.root.winfo_screenheight()

    def fit_window_to_work_area(self, window, width, height, margin=18):
        window.update_idletasks()
        work_x, work_y, work_w, work_h = self.get_work_area()
        fitted_width = min(int(width), max(320, int(work_w) - margin * 2))
        fitted_height = min(int(height), max(240, int(work_h) - margin * 2))
        pos_x = work_x + max(0, (work_w - fitted_width) // 2)
        pos_y = work_y + max(0, (work_h - fitted_height) // 4)
        window.geometry(f"{fitted_width}x{fitted_height}+{pos_x}+{pos_y}")
        return fitted_width, fitted_height

    def center_window(self, window, width, height):
        return self.fit_window_to_work_area(window, width, height)

    def create_scrollable_container(self, parent, padding=18):
        outer = ttk.Frame(parent, style="App.TFrame")
        outer.pack(fill="both", expand=True)

        viewport = tk.Canvas(
            outer,
            bg=TK_BG,
            bd=0,
            highlightthickness=0,
            relief="flat",
        )
        viewport.pack(side="left", fill="both", expand=True)

        scrollbar = ttk.Scrollbar(outer, orient="vertical", command=viewport.yview)
        scrollbar.pack(side="right", fill="y")
        viewport.configure(yscrollcommand=scrollbar.set)

        content = ttk.Frame(viewport, style="App.TFrame", padding=padding)
        content_window = viewport.create_window((0, 0), window=content, anchor="nw")

        def update_scroll_region(_event=None):
            viewport.configure(scrollregion=viewport.bbox("all"))

        def fit_content_width(event):
            viewport.itemconfigure(content_window, width=event.width)

        content.bind("<Configure>", update_scroll_region)
        viewport.bind("<Configure>", fit_content_width)
        return content

    def create_activity_dialog(self, title, status_text, parent):
        dialog = tk.Toplevel(parent)
        dialog.title(title)
        dialog.configure(bg=TK_BG)
        dialog.resizable(False, False)
        dialog.transient(parent)
        dialog.protocol("WM_DELETE_WINDOW", lambda: None)

        outer = ttk.Frame(dialog, style="App.TFrame", padding=18)
        outer.pack(fill="both", expand=True)

        card = ttk.Frame(outer, style="Card.TFrame", padding=18)
        card.pack(fill="both", expand=True)

        ttk.Label(card, text=title, style="DialogTitle.TLabel").pack(anchor="w")
        status_var = tk.StringVar(value=status_text)
        ttk.Label(card, textvariable=status_var, style="Body.TLabel", wraplength=520, justify="left").pack(anchor="w", pady=(6, 12))

        progress = ttk.Progressbar(card, mode="indeterminate", length=520)
        progress.pack(fill="x")
        progress.start(10)

        log_widget = tk.Text(
            card,
            height=12,
            width=74,
            bg=TK_FIELD,
            fg=TK_TEXT,
            insertbackground=TK_TEXT,
            relief="flat",
            bd=0,
            highlightthickness=1,
            highlightbackground=TK_BORDER,
            highlightcolor=TK_ACCENT,
            font=self.font_body_small,
            wrap="word",
        )
        log_widget.pack(fill="both", expand=True, pady=(12, 0))
        log_widget.config(state="disabled")

        close_var = tk.BooleanVar(value=False)
        actions = ttk.Frame(card, style="Card.TFrame")
        actions.pack(fill="x", pady=(12, 0))
        close_button = ttk.Button(actions, text="Close Logs", width=16, style="Secondary.TButton", state="disabled", command=lambda: close_var.set(True))
        close_button.pack(side="right")

        self.center_window(dialog, 620, 360)
        dialog.lift()
        dialog.update_idletasks()

        return {
            "window": dialog,
            "status_var": status_var,
            "progress": progress,
            "log_widget": log_widget,
            "close_button": close_button,
            "close_var": close_var,
        }

    def append_activity_log(self, activity_dialog, message, status_text=None):
        if status_text is not None:
            activity_dialog["status_var"].set(status_text)

        timestamp = time.strftime("%H:%M:%S")
        log_widget = activity_dialog["log_widget"]
        log_widget.config(state="normal")
        log_widget.insert("end", f"[{timestamp}] {message}\n")
        log_widget.see("end")
        log_widget.config(state="disabled")
        activity_dialog["window"].update_idletasks()

    def close_activity_dialog(self, activity_dialog):
        if activity_dialog["window"].winfo_exists():
            activity_dialog["progress"].stop()
            activity_dialog["window"].destroy()

    def sanitize_rtsp_url(self, rtsp_url):
        return re.sub(r"(rtsp://[^:/@]+:)([^@]+)(@)", r"\1****\3", rtsp_url)

    def sanitize_filename(self, value):
        text = os.path.splitext(str(value or "").strip())[0]
        text = re.sub(r'[<>:"/\\|?*]+', " ", text)
        text = re.sub(r"\s+", " ", text).strip(" .")
        return text or DEFAULT_CONFIG_BASENAME

    def build_config_file_path(self, display_name):
        safe_name = self.sanitize_filename(display_name)
        return os.path.join(get_app_base_dir(), f"{safe_name}.json")

    def release_capture(self):
        try:
            if getattr(self, "cap", None) is not None:
                self.cap.release()
        except Exception:
            pass
        self.cap = None

    def run_activity_task(self, parent, title, status_text, worker, timeout_seconds):
        activity = self.create_activity_dialog(title, status_text, parent)
        message_queue = queue.Queue()
        result = {"value": None, "error": None}
        done_var = tk.BooleanVar(value=False)
        started_at = time.time()

        def logger(message, status=None):
            message_queue.put(("log", message, status))

        def target():
            try:
                value = worker(logger)
                message_queue.put(("result", value))
            except Exception as exc:
                message_queue.put(("error", exc))

        thread = threading.Thread(target=target, daemon=True)
        thread.start()

        def poll():
            if not activity["window"].winfo_exists():
                if not done_var.get():
                    result["error"] = TimeoutError(f"{title} window was closed before the task finished.")
                    done_var.set(True)
                return

            try:
                while True:
                    kind, *payload = message_queue.get_nowait()
                    if kind == "log":
                        message, status = payload
                        self.append_activity_log(activity, message, status)
                    elif kind == "result":
                        result["value"] = payload[0]
                        done_var.set(True)
                    elif kind == "error":
                        result["error"] = payload[0]
                        done_var.set(True)
            except queue.Empty:
                pass

            if done_var.get():
                return

            if timeout_seconds is not None and (time.time() - started_at) > timeout_seconds:
                self.append_activity_log(activity, f"{title} timed out after {timeout_seconds} seconds.", "Timed out.")
                result["error"] = TimeoutError(f"{title} timed out after {timeout_seconds} seconds.")
                done_var.set(True)
                return

            activity["window"].after(75, poll)

        poll()
        parent.wait_variable(done_var)

        if result["error"] is not None:
            activity["progress"].stop()
            activity["close_button"].config(state="normal")
            activity["window"].protocol("WM_DELETE_WINDOW", lambda: activity["close_var"].set(True))
            self.append_activity_log(activity, "Review the logs above, then close this window when you are done.", "Task failed.")
            parent.wait_variable(activity["close_var"])
            self.close_activity_dialog(activity)
            raise result["error"]

        self.close_activity_dialog(activity)
        return result["value"]

    def show_connection_dialog(self):
        dialog = tk.Toplevel(self.root)
        dialog.title("Homography Setup")
        dialog.configure(bg=TK_BG)
        dialog.resizable(False, False)

        result = {}
        discovered_devices = []

        username_var = tk.StringVar(value="admin")
        password_var = tk.StringVar(value="")
        rtsp_port_var = tk.StringVar(value="554")
        manual_rtsp_var = tk.StringVar(value=DEFAULT_RTSP)
        discovery_name_var = tk.StringVar(value="")
        manual_name_var = tk.StringVar(value="")
        status_var = tk.StringVar(value="Choose a connection method: scan the LAN for cameras or connect directly with an RTSP URL.")

        outer = self.create_scrollable_container(dialog, padding=18)

        card = ttk.Frame(outer, style="Card.TFrame", padding=22)
        card.pack(fill="both", expand=True)

        ttk.Label(card, text="Homography Camera Setup", style="Title.TLabel").pack(anchor="w")
        ttk.Label(
            card,
            text="This configurator captures a still image for one-time camera calibration. Choose either LAN discovery or direct RTSP, then place four reference points and enter their GPS coordinates.",
            style="Body.TLabel",
            wraplength=700,
            justify="left",
        ).pack(anchor="w", pady=(6, 18))

        notebook = ttk.Notebook(card)
        notebook.pack(fill="both", expand=True)

        discovery_frame = ttk.Frame(notebook, style="Card.TFrame", padding=12)
        notebook.add(discovery_frame, text="LAN Discovery")

        discovery_header = ttk.Frame(discovery_frame, style="Card.TFrame")
        discovery_header.pack(fill="x")
        ttk.Label(discovery_header, text="LAN Camera Discovery", style="DialogTitle.TLabel").pack(side="left", anchor="w")
        ttk.Button(discovery_header, text="Scan LAN", width=16, style="Secondary.TButton", command=lambda: perform_scan()).pack(side="right")

        ttk.Label(
            discovery_frame,
            text="Select a detected camera to connect straight into live view. Reolink cameras usually need valid device credentials, and RTSP/ONVIF must be enabled on supported models.",
            style="Body.TLabel",
            wraplength=700,
            justify="left",
        ).pack(anchor="w", pady=(8, 12))

        tree_container = ttk.Frame(discovery_frame, style="Card.TFrame")
        tree_container.pack(fill="both", expand=True)

        columns = ("name", "ip", "ports", "source")
        tree = ttk.Treeview(tree_container, columns=columns, show="headings", height=10)
        tree.heading("name", text="Camera")
        tree.heading("ip", text="IP Address")
        tree.heading("ports", text="Open Ports")
        tree.heading("source", text="Detection")
        tree.column("name", width=250, anchor="w")
        tree.column("ip", width=140, anchor="center")
        tree.column("ports", width=140, anchor="center")
        tree.column("source", width=150, anchor="center")
        tree.pack(side="left", fill="both", expand=True)

        scrollbar = ttk.Scrollbar(tree_container, orient="vertical", command=tree.yview)
        scrollbar.pack(side="right", fill="y")
        tree.configure(yscrollcommand=scrollbar.set)

        discovery_name_frame = ttk.Frame(discovery_frame, style="Card.TFrame")
        discovery_name_frame.pack(fill="x", pady=(14, 0))
        self.build_labeled_entry(discovery_name_frame, "Camera Name", discovery_name_var)

        credentials = ttk.Frame(discovery_frame, style="Card.TFrame")
        credentials.pack(fill="x", pady=(4, 0))

        username_frame = ttk.Frame(credentials, style="Card.TFrame")
        username_frame.pack(side="left", fill="x", expand=True, padx=(0, 8))
        password_frame = ttk.Frame(credentials, style="Card.TFrame")
        password_frame.pack(side="left", fill="x", expand=True, padx=8)
        port_frame = ttk.Frame(credentials, style="Card.TFrame")
        port_frame.pack(side="left", fill="x", expand=True, padx=(8, 0))

        self.build_labeled_entry(username_frame, "Username", username_var)
        self.build_labeled_entry(password_frame, "Password", password_var, show="*")
        self.build_labeled_entry(port_frame, "RTSP Port", rtsp_port_var)

        discovery_actions = ttk.Frame(discovery_frame, style="Card.TFrame", padding=(0, 4, 0, 6))
        discovery_actions.pack(fill="x", pady=(16, 0))
        ttk.Button(discovery_actions, text="Connect Selected", width=18, style="Primary.TButton", command=lambda: connect_selected()).pack(side="right")

        manual_frame = ttk.Frame(notebook, style="Card.TFrame", padding=18)
        notebook.add(manual_frame, text="RTSP")
        ttk.Label(manual_frame, text="Direct RTSP Connection", style="DialogTitle.TLabel").pack(anchor="w")
        ttk.Label(
            manual_frame,
            text="Paste the camera stream URL here if you want to connect directly by RTSP instead of scanning the LAN.",
            style="Body.TLabel",
            wraplength=700,
            justify="left",
        ).pack(anchor="w", pady=(6, 12))

        self.build_labeled_entry(manual_frame, "RTSP URL", manual_rtsp_var)
        self.build_labeled_entry(manual_frame, "Camera Name", manual_name_var)
        ttk.Label(
            manual_frame,
            text="Example: rtsp://admin:YOUR_PASSWORD@192.168.0.234:554/Preview_01_main",
            style="Hint.TLabel",
            wraplength=700,
            justify="left",
        ).pack(anchor="w", pady=(2, 8))

        manual_actions = ttk.Frame(manual_frame, style="Card.TFrame", padding=(0, 4, 0, 6))
        manual_actions.pack(fill="x", pady=(10, 0))
        ttk.Button(manual_actions, text="Connect RTSP", width=18, style="Primary.TButton", command=lambda: connect_manual_rtsp()).pack(side="right")

        footer = ttk.Frame(card, style="Card.TFrame")
        footer.pack(fill="x", pady=(18, 0))

        ttk.Label(footer, textvariable=status_var, style="Hint.TLabel", wraplength=620, justify="left").pack(side="left", anchor="w")

        footer_actions = ttk.Frame(footer, style="Card.TFrame")
        footer_actions.pack(side="right")
        ttk.Button(footer_actions, text="Cancel", style="Secondary.TButton", command=dialog.destroy).pack(side="right")

        def clear_tree():
            for item_id in tree.get_children():
                tree.delete(item_id)

        def populate_tree(devices):
            clear_tree()
            for index, device in enumerate(devices):
                values = (
                    device["display_name"],
                    device["ip"],
                    ", ".join(str(port) for port in device["ports"]) or "-",
                    device["source"],
                )
                tree.insert("", "end", iid=str(index), values=values)

        def sync_selected_camera_name(_event=None):
            selection = tree.selection()
            if not selection:
                return
            try:
                selected_index = int(selection[0])
                discovery_name_var.set(discovered_devices[selected_index]["display_name"])
            except (ValueError, IndexError):
                pass

        def perform_scan():
            status_var.set("Scanning local network for RTSP and ONVIF camera endpoints...")
            dialog.config(cursor="watch")
            dialog.update_idletasks()

            try:
                devices = self.run_activity_task(
                    dialog,
                    "LAN Scan",
                    "Scanning local network for cameras...",
                    lambda logger: self.discover_lan_cameras(logger=logger),
                    timeout_seconds=SCAN_ACTIVITY_TIMEOUT_SECONDS,
                )
            except Exception as exc:
                dialog.config(cursor="")
                messagebox.showerror("Scan Error", f"LAN discovery failed:\n{exc}", parent=dialog)
                status_var.set("LAN scan failed. You can still connect directly with RTSP.")
                return

            dialog.config(cursor="")
            discovered_devices.clear()
            discovered_devices.extend(devices)
            populate_tree(discovered_devices)

            if discovered_devices:
                tree.selection_set("0")
                tree.focus("0")
                sync_selected_camera_name()
                status_var.set(f"Found {len(discovered_devices)} camera candidate(s). Select one and connect.")
            else:
                status_var.set("No camera candidates found on the current LAN. You can still connect directly with RTSP.")

        def connect_selected():
            selection = tree.selection()
            if not selection:
                messagebox.showinfo("No Camera Selected", "Select a discovered camera first.", parent=dialog)
                return

            try:
                selected_index = int(selection[0])
                device = discovered_devices[selected_index]
            except (ValueError, IndexError):
                messagebox.showerror("Selection Error", "The selected camera entry could not be read.", parent=dialog)
                return

            username = username_var.get().strip() or "admin"
            password = password_var.get()
            rtsp_port_text = rtsp_port_var.get().strip() or "554"

            try:
                rtsp_port = int(rtsp_port_text)
            except ValueError:
                messagebox.showerror("Invalid RTSP Port", "RTSP port must be a whole number.", parent=dialog)
                return

            status_var.set(f"Connecting to {device['ip']}...")
            dialog.config(cursor="watch")
            dialog.update_idletasks()
            try:
                cap, frame, resolved_rtsp = self.run_activity_task(
                    dialog,
                    "Camera Connect",
                    f"Connecting to {device['ip']}...",
                    lambda logger: self.connect_discovered_camera(device, username, password, rtsp_port, logger),
                    timeout_seconds=CONNECT_ACTIVITY_TIMEOUT_SECONDS,
                )
            except Exception as exc:
                dialog.config(cursor="")
                messagebox.showerror(
                    "Connection Failed",
                    f"Could not open the live stream from the selected camera.\n\n{exc}",
                    parent=dialog,
                )
                status_var.set("Connection failed. Try a different camera or connect directly with RTSP.")
                return

            dialog.config(cursor="")
            display_name = discovery_name_var.get().strip() or device["display_name"]
            if cap is None:
                messagebox.showerror(
                    "Connection Failed",
                    "Could not open the live stream from the selected camera.\n\nCheck the camera credentials and make sure RTSP or ONVIF support is enabled on the device.",
                    parent=dialog,
                )
                status_var.set("Connection failed. Try a different camera or connect directly with RTSP.")
                return

            result["method"] = "lan_discovery"
            result["rtsp_url"] = resolved_rtsp
            result["cap"] = cap
            result["frame"] = frame
            result["meta"] = {
                "camera_ip": device["ip"],
                "display_name": display_name,
                "vendor": device["vendor"],
                "ports": device["ports"],
                "source": device["source"],
                "username": username,
                "password_blank": password == "",
            }
            dialog.destroy()

        def connect_manual_rtsp():
            rtsp_url = manual_rtsp_var.get().strip()
            if not rtsp_url:
                messagebox.showerror("Missing RTSP URL", "Enter a valid RTSP URL first.", parent=dialog)
                return

            status_var.set("Connecting to RTSP stream...")
            dialog.config(cursor="watch")
            dialog.update_idletasks()
            try:
                cap, frame, resolved_rtsp = self.run_activity_task(
                    dialog,
                    "RTSP Connect",
                    "Connecting to RTSP stream...",
                    lambda logger: self.connect_direct_rtsp(rtsp_url, logger),
                    timeout_seconds=CONNECT_ACTIVITY_TIMEOUT_SECONDS,
                )
            except Exception as exc:
                dialog.config(cursor="")
                messagebox.showerror("Connection Failed", f"Could not open the RTSP stream.\n\n{exc}", parent=dialog)
                status_var.set("RTSP connection failed. Please verify the stream URL.")
                return
            dialog.config(cursor="")
            display_name = manual_name_var.get().strip() or self.extract_ip_from_text(rtsp_url) or "RTSP Stream"

            if cap is None:
                messagebox.showerror("Connection Failed", "Could not open the RTSP stream.", parent=dialog)
                status_var.set("RTSP connection failed. Please verify the stream URL.")
                return

            result["method"] = "manual_rtsp"
            result["rtsp_url"] = resolved_rtsp
            result["cap"] = cap
            result["frame"] = frame
            result["meta"] = {
                "camera_ip": self.extract_ip_from_text(rtsp_url),
                "display_name": display_name,
                "vendor": "",
                "ports": [],
                "source": "manual_rtsp",
            }
            dialog.destroy()

        dialog.protocol("WM_DELETE_WINDOW", dialog.destroy)
        dialog.bind("<Return>", lambda _: connect_manual_rtsp() if notebook.index(notebook.select()) == 1 else connect_selected())
        dialog.bind("<Escape>", lambda _: dialog.destroy())
        tree.bind("<<TreeviewSelect>>", sync_selected_camera_name)
        dialog.grab_set()
        dialog.lift()

        dialog.minsize(960, 840)
        self.center_window(dialog, 960, 840)
        self.root.wait_window(dialog)
        return result or None

    def discover_lan_cameras(self, logger=None):
        logger = logger or (lambda message, status=None: None)
        devices = {}
        local_addresses = self.get_local_ipv4_addresses()
        if not local_addresses:
            logger("No private IPv4 addresses were found on this machine.", "No LAN interfaces found.")
            return []

        logger(f"Local interfaces detected: {', '.join(local_addresses)}")

        logger("Running ONVIF discovery probe...", "Running ONVIF discovery...")
        for discovered in self.run_onvif_discovery():
            devices[discovered["ip"]] = discovered
            logger(f"ONVIF device discovered: {discovered['display_name']} ({discovered['ip']})")

        candidate_hosts = []
        seen_hosts = set()
        for subnet in self.get_candidate_subnets(local_addresses):
            logger(f"Queueing subnet scan for {subnet}")
            for host in subnet.hosts():
                ip_text = str(host)
                if ip_text in local_addresses or ip_text in seen_hosts:
                    continue
                seen_hosts.add(ip_text)
                candidate_hosts.append(ip_text)

        logger(f"Probing {len(candidate_hosts)} LAN address(es) on common camera ports...", "Probing LAN hosts...")
        with concurrent.futures.ThreadPoolExecutor(max_workers=LAN_SCAN_WORKERS) as executor:
            for scanned in executor.map(self.probe_camera_host, candidate_hosts):
                if not scanned:
                    continue

                current = devices.get(scanned["ip"])
                if current is None:
                    devices[scanned["ip"]] = scanned
                else:
                    current["ports"] = sorted(set(current["ports"]) | set(scanned["ports"]))
                    current["source"] = ", ".join(sorted(set(part.strip() for part in (current["source"] + "," + scanned["source"]).split(",") if part.strip())))
                    if not current["vendor"] or current["vendor"] == "Potential Camera":
                        current["vendor"] = scanned["vendor"]
                    if current["display_name"].startswith("Camera "):
                        current["display_name"] = scanned["display_name"]
                logger(f"Camera candidate: {scanned['display_name']} ({scanned['ip']}) ports {', '.join(str(port) for port in scanned['ports'])}")

        results = list(devices.values())
        results.sort(key=lambda device: (0 if device["vendor"] == "Reolink" else 1, 0 if 554 in device["ports"] else 1, device["ip"]))
        logger(f"Discovery completed. {len(results)} camera candidate(s) ready.")
        return results

    def get_local_ipv4_addresses(self):
        addresses = set()

        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.connect(("8.8.8.8", 80))
                address = sock.getsockname()[0]
                if self.is_private_ipv4(address):
                    addresses.add(address)
        except OSError:
            pass

        try:
            hostname = socket.gethostname()
            for info in socket.getaddrinfo(hostname, None, socket.AF_INET, socket.SOCK_DGRAM):
                address = info[4][0]
                if self.is_private_ipv4(address):
                    addresses.add(address)
        except OSError:
            pass

        addresses.update(self.parse_system_ipv4_addresses())
        return sorted(addresses)

    def parse_system_ipv4_addresses(self):
        addresses = set()
        commands = [["ipconfig"]] if os.name == "nt" else [["ip", "-4", "addr"], ["ifconfig"]]

        for command in commands:
            try:
                output = subprocess.check_output(command, text=True, encoding="utf-8", errors="ignore")
            except (OSError, subprocess.CalledProcessError):
                continue

            for address in re.findall(r"(\d+\.\d+\.\d+\.\d+)", output):
                if self.is_private_ipv4(address):
                    addresses.add(address)

        return addresses

    def is_private_ipv4(self, address):
        try:
            ip_obj = ipaddress.ip_address(address)
        except ValueError:
            return False
        return ip_obj.version == 4 and ip_obj.is_private and not ip_obj.is_loopback and not ip_obj.is_link_local

    def get_candidate_subnets(self, addresses):
        subnets = []
        seen = set()

        for address in addresses:
            subnet = ipaddress.ip_network(f"{address}/24", strict=False)
            if subnet.network_address in seen:
                continue
            seen.add(subnet.network_address)
            subnets.append(subnet)

        return subnets[:2]

    def run_onvif_discovery(self):
        message_id = uuid.uuid4()
        payload = f"""<?xml version="1.0" encoding="UTF-8"?>
<e:Envelope xmlns:e="http://www.w3.org/2003/05/soap-envelope"
            xmlns:w="http://schemas.xmlsoap.org/ws/2004/08/addressing"
            xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery"
            xmlns:dn="http://www.onvif.org/ver10/network/wsdl">
  <e:Header>
    <w:MessageID>uuid:{message_id}</w:MessageID>
    <w:To>urn:schemas-xmlsoap-org:ws:2005:04:discovery</w:To>
    <w:Action>http://schemas.xmlsoap.org/ws/2005/04/discovery/Probe</w:Action>
  </e:Header>
  <e:Body>
    <d:Probe>
      <d:Types>dn:NetworkVideoTransmitter</d:Types>
    </d:Probe>
  </e:Body>
</e:Envelope>"""

        discovered = {}
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)

        try:
            sock.settimeout(0.35)
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
            sock.bind(("", 0))
            sock.sendto(payload.encode("utf-8"), ("239.255.255.250", 3702))

            deadline = time.time() + 1.8
            while time.time() < deadline:
                try:
                    packet, sender = sock.recvfrom(65535)
                except socket.timeout:
                    continue

                parsed = self.parse_onvif_response(packet.decode("utf-8", errors="ignore"), sender[0])
                if parsed:
                    discovered[parsed["ip"]] = parsed
        except OSError:
            return []
        finally:
            sock.close()

        return list(discovered.values())

    def parse_onvif_response(self, xml_text, fallback_ip):
        try:
            root = ET.fromstring(xml_text)
        except ET.ParseError:
            return None

        text_blob = xml_text.lower()
        vendor = "Reolink" if "reolink" in text_blob else "ONVIF Camera"

        urls = re.findall(r"https?://(\d+\.\d+\.\d+\.\d+)(?::(\d+))?", xml_text)
        ip_address = fallback_ip
        ports = []
        if urls:
            ip_address = urls[0][0]
            for _, port_text in urls:
                if port_text.isdigit():
                    ports.append(int(port_text))

        scopes = []
        for element in root.iter():
            if element.tag.endswith("Scopes") and element.text:
                scopes.append(element.text.strip())

        display_name = f"{vendor} {ip_address}"
        scopes_text = " ".join(scopes)
        match = re.search(r"onvif://www\.onvif\.org/name/([^\s/]+)", scopes_text, re.IGNORECASE)
        if match:
            display_name = match.group(1).replace("_", " ")
        elif vendor == "Reolink":
            display_name = f"Reolink {ip_address}"

        return {
            "ip": ip_address,
            "vendor": vendor,
            "display_name": display_name,
            "ports": sorted(set(port for port in ports if port > 0) | {8000}),
            "source": "ONVIF discovery",
        }

    def probe_camera_host(self, ip_address):
        open_ports = []
        for port in COMMON_CAMERA_PORTS:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                sock.settimeout(LAN_SCAN_TIMEOUT_SECONDS)
                try:
                    if sock.connect_ex((ip_address, port)) == 0:
                        open_ports.append(port)
                except OSError:
                    continue

        if not open_ports:
            return None

        vendor, title = self.fetch_http_identity(ip_address, open_ports)
        score = 0
        if 554 in open_ports:
            score += 2
        if 8000 in open_ports or 9000 in open_ports:
            score += 2
        if vendor in {"Reolink", "ONVIF Camera", "IP Camera"}:
            score += 2
        if 80 in open_ports or 443 in open_ports:
            score += 1

        if score < 3:
            return None

        display_name = title or (f"{vendor} {ip_address}" if vendor != "Potential Camera" else f"Camera {ip_address}")
        return {
            "ip": ip_address,
            "vendor": vendor,
            "display_name": display_name,
            "ports": sorted(open_ports),
            "source": "Port scan",
        }

    def fetch_http_identity(self, ip_address, open_ports):
        for port in (80, 443):
            if port not in open_ports:
                continue

            scheme = "https" if port == 443 else "http"
            context = ssl._create_unverified_context() if scheme == "https" else None
            request = Request(f"{scheme}://{ip_address}:{port}/", headers={"User-Agent": "WavetechConfigurator/1.0"})

            try:
                with urlopen(request, timeout=0.6, context=context) as response:
                    server = response.headers.get("Server", "")
                    body = response.read(512).decode("utf-8", errors="ignore")
            except HTTPError as exc:
                server = exc.headers.get("Server", "")
                try:
                    body = exc.read(512).decode("utf-8", errors="ignore")
                except OSError:
                    body = ""
            except (OSError, URLError, ValueError):
                continue

            blob = f"{server} {body}".lower()
            title_match = re.search(r"<title>\s*(.*?)\s*</title>", body, re.IGNORECASE | re.DOTALL)
            title = title_match.group(1).strip() if title_match else ""

            if "reolink" in blob:
                return "Reolink", title or f"Reolink {ip_address}"
            if "onvif" in blob:
                return "ONVIF Camera", title
            if "camera" in blob or "network video" in blob or "ipcam" in blob or "ipc" in blob:
                return "IP Camera", title

        return "Potential Camera", ""

    def build_discovered_rtsp_urls(self, host, username, password, port):
        safe_username = quote(username, safe="")
        safe_password = quote(password, safe="")
        auth = f"{safe_username}:{safe_password}@"

        candidates = []
        for path in ("Preview_01_main", "h264Preview_01_main", "", "Preview_01_sub"):
            if path:
                candidates.append(f"rtsp://{auth}{host}:{port}/{path}")
            else:
                candidates.append(f"rtsp://{auth}{host}:{port}/")

        return candidates

    def connect_discovered_camera(self, device, username, password, rtsp_port, logger):
        logger(f"Selected camera: {device['display_name']} ({device['ip']})", f"Connecting to {device['ip']}...")
        logger(f"Using username '{username}' and RTSP port {rtsp_port}.")
        rtsp_candidates = self.build_discovered_rtsp_urls(device["ip"], username, password, rtsp_port)
        result = self.open_stream_from_candidates(rtsp_candidates, logger=logger)
        if result[0] is None:
            raise ConnectionError("No candidate RTSP stream returned a frame. Check credentials, RTSP settings, or the selected device.")
        return result

    def connect_direct_rtsp(self, rtsp_url, logger):
        logger(f"Trying direct RTSP URL: {self.sanitize_rtsp_url(rtsp_url)}", "Connecting to RTSP stream...")
        result = self.open_stream_from_candidates([rtsp_url], logger=logger)
        if result[0] is None:
            raise ConnectionError("The RTSP stream did not return a readable frame. Verify the URL, credentials, and camera RTSP support.")
        return result

    def create_video_capture(self, rtsp_url):
        capture_kwargs = []
        if hasattr(cv2, "CAP_PROP_OPEN_TIMEOUT_MSEC"):
            capture_kwargs.extend([cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, RTSP_OPEN_TIMEOUT_MSEC])
        if hasattr(cv2, "CAP_PROP_READ_TIMEOUT_MSEC"):
            capture_kwargs.extend([cv2.CAP_PROP_READ_TIMEOUT_MSEC, RTSP_READ_TIMEOUT_MSEC])

        if capture_kwargs and hasattr(cv2, "CAP_FFMPEG"):
            try:
                return cv2.VideoCapture(rtsp_url, cv2.CAP_FFMPEG, capture_kwargs)
            except (cv2.error, TypeError):
                pass

        return cv2.VideoCapture(rtsp_url)

    def open_stream_from_candidates(self, rtsp_candidates, logger=None):
        logger = logger or (lambda message, status=None: None)
        logger(f"Trying {len(rtsp_candidates)} RTSP candidate stream(s)...")

        for rtsp_url in rtsp_candidates:
            logger(f"Opening {self.sanitize_rtsp_url(rtsp_url)}", "Opening RTSP stream...")
            capture = self.create_video_capture(rtsp_url)
            if not capture.isOpened():
                logger("OpenCV could not open this stream.")
                capture.release()
                continue

            ok, frame = capture.read()
            if ok and frame is not None:
                logger("Stream opened and first frame received.", "Stream connected.")
                return capture, frame, rtsp_url

            logger("Stream opened but no frame was received. Trying the next candidate.")
            capture.release()

        logger("All RTSP candidates were exhausted without a successful frame.", "Connection failed.")
        return None, None, None

    def extract_ip_from_text(self, text):
        match = re.search(r"(\d+\.\d+\.\d+\.\d+)", text)
        return match.group(1) if match else ""

    def prompt_reference_point(self, point_index, image_point):
        dialog = tk.Toplevel(self.root)
        dialog.title(f"Reference Point P{point_index}")
        dialog.configure(bg=TK_BG)
        dialog.resizable(False, False)

        result = {"value": None}
        latitude_var = tk.StringVar()
        longitude_var = tk.StringVar()

        outer = ttk.Frame(dialog, style="App.TFrame", padding=18)
        outer.pack(fill="both", expand=True)

        card = ttk.Frame(outer, style="Card.TFrame", padding=20)
        card.pack(fill="both", expand=True)

        ttk.Label(card, text=f"Reference Point P{point_index}", style="DialogTitle.TLabel").pack(anchor="w")
        ttk.Label(
            card,
            text=f"Enter the GPS position that matches the clicked pixel at x={image_point[0]}, y={image_point[1]}. Use the boat waterline point and keep the point order consistent around the scene.",
            style="Body.TLabel",
            wraplength=380,
            justify="left",
        ).pack(anchor="w", pady=(6, 16))

        self.build_labeled_entry(card, "Latitude", latitude_var)
        self.build_labeled_entry(card, "Longitude", longitude_var)

        ttk.Label(
            card,
            text="Example workflow: P1 -> P2 -> P3 -> P4 clockwise around the visible water plane.",
            style="Hint.TLabel",
            wraplength=380,
            justify="left",
        ).pack(anchor="w", pady=(2, 0))

        actions = ttk.Frame(card, style="Card.TFrame")
        actions.pack(fill="x", pady=(18, 0))

        def submit():
            latitude_text = latitude_var.get().strip()
            longitude_text = longitude_var.get().strip()

            try:
                latitude = float(latitude_text)
                longitude = float(longitude_text)
            except ValueError:
                messagebox.showerror("Invalid GPS", "Latitude and longitude must be valid decimal numbers.", parent=dialog)
                return

            if not (-90.0 <= latitude <= 90.0) or not (-180.0 <= longitude <= 180.0):
                messagebox.showerror("Invalid GPS", "Latitude or longitude is out of range.", parent=dialog)
                return

            result["value"] = {"latitude": latitude, "longitude": longitude}
            dialog.destroy()

        def cancel():
            dialog.destroy()

        ttk.Button(actions, text="Cancel", style="Secondary.TButton", command=cancel).pack(side="right")
        ttk.Button(actions, text="Save Point", style="Primary.TButton", command=submit).pack(side="right", padx=(0, 10))

        dialog.protocol("WM_DELETE_WINDOW", cancel)
        dialog.bind("<Return>", lambda _: submit())
        dialog.bind("<Escape>", lambda _: cancel())
        dialog.grab_set()
        dialog.lift()

        self.center_window(dialog, 460, 310)
        self.root.wait_window(dialog)
        return result["value"]

    def update_layout(self):
        toolbar_top = self.gui_h + 14
        self.toolbar_rect = (12, self.gui_h + 8, self.gui_w - 12, self.gui_h + UI_BAR_HEIGHT - 10)
        self.header_rect = (18, 18, min(self.gui_w - 18, 18 + max(430, int(self.gui_w * 0.42))), 108)

        self.buttons = {}
        button_specs = [("save", 104), ("roi", 96), ("undo", 104), ("reset", 110)]
        cursor_x = 20

        for name, width in button_specs:
            self.buttons[name] = (cursor_x, toolbar_top, cursor_x + width, toolbar_top + BUTTON_HEIGHT)
            cursor_x += width + BUTTON_GAP

        quit_width = 112
        self.buttons["quit"] = (
            self.gui_w - 20 - quit_width,
            toolbar_top,
            self.gui_w - 20,
            toolbar_top + BUTTON_HEIGHT,
        )

    def point_in_rect(self, x, y, rect):
        return rect[0] <= x <= rect[2] and rect[1] <= y <= rect[3]

    def show_toast(self, message, color=COLOR_CALIBRATION_BORDER):
        self.toast_message = message
        self.toast_color = color
        self.toast_until = time.time() + TOAST_DURATION_SECONDS

    def request_shutdown(self):
        if self.shutdown_requested:
            return

        self.shutdown_requested = True
        self.running = False

        try:
            self.release_capture()
        except Exception:
            pass

        try:
            cv2.destroyWindow(self.window_name)
        except Exception:
            pass

        try:
            cv2.destroyAllWindows()
        except Exception:
            pass

    def get_scaled_point(self, point):
        return (int(point[0] * self.scale_factor), int(point[1] * self.scale_factor))

    def get_canvas_height(self):
        return self.gui_h + UI_BAR_HEIGHT

    def get_max_scroll_offset(self):
        return max(0, self.get_canvas_height() - self.viewport_h)

    def clamp_scroll_offset(self):
        self.scroll_offset_y = max(0, min(int(self.scroll_offset_y), self.get_max_scroll_offset()))
        return self.scroll_offset_y

    def scroll_by(self, delta_y):
        previous = self.scroll_offset_y
        self.scroll_offset_y = previous + int(delta_y)
        self.clamp_scroll_offset()
        return self.scroll_offset_y != previous

    def get_scrollbar_track_rect(self):
        if self.get_max_scroll_offset() <= 0:
            return None
        return (self.gui_w - 10 - SCROLLBAR_WIDTH, 14, self.gui_w - 10, self.viewport_h - 14)

    def get_scrollbar_thumb_rect(self):
        track = self.get_scrollbar_track_rect()
        if track is None:
            return None

        track_h = max(1, track[3] - track[1])
        thumb_h = max(56, int(track_h * (self.viewport_h / max(1, self.get_canvas_height()))))
        thumb_h = min(track_h, thumb_h)
        travel = max(1, track_h - thumb_h)
        max_scroll = self.get_max_scroll_offset()
        offset_ratio = 0.0 if max_scroll <= 0 else self.scroll_offset_y / max_scroll
        thumb_top = track[1] + int(travel * offset_ratio)
        return (track[0], thumb_top, track[2], thumb_top + thumb_h)

    def handle_scrollbar_press(self, x, y):
        track = self.get_scrollbar_track_rect()
        if track is None or not self.point_in_rect(x, y, track):
            return False

        thumb = self.get_scrollbar_thumb_rect()
        if thumb is not None and self.point_in_rect(x, y, thumb):
            self.scrollbar_dragging = True
            self.scrollbar_drag_start_y = y
            self.scrollbar_drag_start_offset = self.scroll_offset_y
            return True

        if thumb is not None:
            page_amount = max(60, self.viewport_h - 80)
            if y < thumb[1]:
                self.scroll_by(-page_amount)
            elif y > thumb[3]:
                self.scroll_by(page_amount)
        return True

    def update_scrollbar_drag(self, y):
        if not self.scrollbar_dragging:
            return

        track = self.get_scrollbar_track_rect()
        thumb = self.get_scrollbar_thumb_rect()
        max_scroll = self.get_max_scroll_offset()
        if track is None or thumb is None or max_scroll <= 0:
            return

        thumb_h = max(1, thumb[3] - thumb[1])
        travel = max(1, (track[3] - track[1]) - thumb_h)
        delta_pixels = y - self.scrollbar_drag_start_y
        delta_ratio = delta_pixels / travel
        self.scroll_offset_y = int(round(self.scrollbar_drag_start_offset + (delta_ratio * max_scroll)))
        self.clamp_scroll_offset()

    def get_adaptive_font_scale(
        self,
        text,
        width,
        height,
        font=cv2.FONT_HERSHEY_SIMPLEX,
        thickness=1,
        max_scale=1.0,
        min_scale=0.35,
    ):
        width = max(1, int(width))
        height = max(1, int(height))

        for scale in np.arange(max_scale, min_scale - 0.01, -0.05):
            (text_w, text_h), _ = cv2.getTextSize(text, font, float(scale), thickness)
            if text_w <= width * 0.9 and text_h <= height * 0.8:
                return float(scale)
        return min_scale

    def mouse_callback(self, event, x, y, flags, param):
        if event == cv2.EVENT_MOUSEWHEEL:
            self.scroll_by(-SCROLL_STEP if flags > 0 else SCROLL_STEP)
            return

        if event == cv2.EVENT_LBUTTONUP:
            self.scrollbar_dragging = False
            return

        if event == cv2.EVENT_MOUSEMOVE and self.scrollbar_dragging:
            self.update_scrollbar_drag(y)
            return

        if event == cv2.EVENT_LBUTTONDOWN:
            if self.handle_scrollbar_press(x, y):
                return

            content_y = y + self.scroll_offset_y
            if content_y >= self.gui_h:
                self.handle_ui_click(x, content_y)
                return

            native_x = int(x / self.scale_factor)
            native_y = int(content_y / self.scale_factor)
            if self.roi_edit_mode:
                self.add_roi_point((native_x, native_y))
            elif len(self.calibration_points) < REQUIRED_HOMOGRAPHY_POINTS:
                self.add_calibration_point((native_x, native_y))
            else:
                self.preview_projection = self.project_pixel_to_geo((native_x, native_y))
                if self.preview_projection:
                    self.show_toast(
                        f"Preview GPS: {self.preview_projection['latitude']:.6f}, {self.preview_projection['longitude']:.6f}",
                        COLOR_PREVIEW,
                    )

    def handle_ui_click(self, x, y):
        for name, rect in self.buttons.items():
            if not self.point_in_rect(x, y, rect):
                continue

            if name == "save":
                self.save_config()
            elif name == "roi":
                self.toggle_roi_mode()
            elif name == "undo":
                self.undo_last_action()
            elif name == "reset":
                self.reset_calibration()
            elif name == "quit":
                self.request_shutdown()
            return

    def add_calibration_point(self, image_point):
        point_index = len(self.calibration_points) + 1
        gps_value = self.prompt_reference_point(point_index, image_point)
        if not gps_value:
            return

        self.calibration_points.append(
            {
                "id": f"P{point_index}",
                "image": [int(image_point[0]), int(image_point[1])],
                "latitude": gps_value["latitude"],
                "longitude": gps_value["longitude"],
            }
        )
        self.preview_projection = None
        self.recompute_homography()

        if len(self.calibration_points) < REQUIRED_HOMOGRAPHY_POINTS:
            self.show_toast(f"Saved anchor P{point_index}", COLOR_CALIBRATION_BORDER)
        else:
            self.show_toast("Homography is ready. Click anywhere to preview mapped GPS.", COLOR_READY)

    def toggle_roi_mode(self):
        if self.homography_matrix is None:
            self.show_toast("Finish the four homography points before editing the ROI mask.", COLOR_WARNING)
            return

        self.roi_edit_mode = not self.roi_edit_mode
        self.preview_projection = None
        if self.roi_edit_mode:
            self.show_toast("ROI mode enabled. Click around the allowed detection zone.", COLOR_PREVIEW)
            return

        if self.roi_points and len(self.roi_points) < 3:
            self.show_toast("ROI needs at least 3 points or clear it before saving.", COLOR_WARNING)
        elif len(self.roi_points) >= 3:
            self.show_toast("ROI mask is ready. Click Save to include it in the config.", COLOR_READY)
        else:
            self.show_toast("ROI mode disabled.", COLOR_BORDER)

    def add_roi_point(self, image_point):
        self.roi_points.append([int(image_point[0]), int(image_point[1])])
        point_count = len(self.roi_points)
        if point_count < 3:
            self.show_toast(f"Saved ROI point R{point_count}", COLOR_PREVIEW)
        else:
            self.show_toast(f"ROI polygon now has {point_count} points", COLOR_READY)

    def undo_last_action(self):
        if self.preview_projection is not None:
            self.preview_projection = None
            self.show_toast("Cleared the last preview point", COLOR_PREVIEW)
            return

        if self.roi_edit_mode:
            if not self.roi_points:
                self.show_toast("No ROI points to undo", COLOR_BORDER)
                return
            removed_index = len(self.roi_points)
            self.roi_points.pop()
            self.show_toast(f"Removed ROI point R{removed_index}", COLOR_PREVIEW)
            return

        if not self.calibration_points:
            self.show_toast("No calibration points to undo", COLOR_BORDER)
            return

        removed = self.calibration_points.pop()
        self.recompute_homography()
        self.show_toast(f"Removed {removed['id']}", COLOR_CALIBRATION_BORDER)

    def reset_calibration(self):
        if not self.calibration_points and self.preview_projection is None and not self.roi_points:
            self.show_toast("Calibration is already empty", COLOR_BORDER)
            return

        should_reset = messagebox.askyesno(
            "Reset Calibration",
            "Clear all homography points and start over?",
            parent=self.root,
        )
        if not should_reset:
            return

        self.calibration_points = []
        self.preview_projection = None
        self.roi_points = []
        self.roi_edit_mode = False
        self.recompute_homography()
        self.show_toast("Cleared all calibration and ROI points", COLOR_WARNING)

    def recompute_homography(self):
        self.homography_matrix = None
        self.inverse_homography_matrix = None
        self.geo_origin = None

        if len(self.calibration_points) < REQUIRED_HOMOGRAPHY_POINTS:
            return

        origin_lat = self.calibration_points[0]["latitude"]
        origin_lon = self.calibration_points[0]["longitude"]
        cos_lat = math.cos(math.radians(origin_lat))
        if abs(cos_lat) < 1e-9:
            messagebox.showerror("Homography Error", "The GPS origin is too close to the poles for this projection.", parent=self.root)
            return

        self.geo_origin = {
            "latitude": origin_lat,
            "longitude": origin_lon,
            "cos_lat": cos_lat,
        }

        image_points = np.array([point["image"] for point in self.calibration_points], dtype=np.float32)
        local_points = []

        for point in self.calibration_points:
            east_m, north_m = self.geo_to_local(point["latitude"], point["longitude"])
            point["local_xy_m"] = [east_m, north_m]
            local_points.append([east_m, north_m])

        local_points = np.array(local_points, dtype=np.float32)

        if abs(cv2.contourArea(image_points)) < 10:
            messagebox.showerror("Homography Error", "The selected image points are too close together or nearly collinear.", parent=self.root)
            return

        try:
            self.homography_matrix = cv2.getPerspectiveTransform(image_points, local_points)
            self.inverse_homography_matrix = np.linalg.inv(self.homography_matrix)
        except cv2.error as exc:
            self.homography_matrix = None
            self.inverse_homography_matrix = None
            messagebox.showerror("Homography Error", f"OpenCV could not compute the homography matrix:\n{exc}", parent=self.root)
        except np.linalg.LinAlgError:
            self.homography_matrix = None
            self.inverse_homography_matrix = None
            messagebox.showerror("Homography Error", "The computed homography matrix is singular.", parent=self.root)

    def geo_to_local(self, latitude, longitude):
        origin_lat = self.geo_origin["latitude"]
        origin_lon = self.geo_origin["longitude"]
        cos_lat = self.geo_origin["cos_lat"]

        east_m = math.radians(longitude - origin_lon) * EARTH_RADIUS_METERS * cos_lat
        north_m = math.radians(latitude - origin_lat) * EARTH_RADIUS_METERS
        return east_m, north_m

    def local_to_geo(self, east_m, north_m):
        origin_lat = self.geo_origin["latitude"]
        origin_lon = self.geo_origin["longitude"]
        cos_lat = self.geo_origin["cos_lat"]

        latitude = origin_lat + math.degrees(north_m / EARTH_RADIUS_METERS)
        longitude = origin_lon + math.degrees(east_m / (EARTH_RADIUS_METERS * cos_lat))
        return latitude, longitude

    def project_pixel_to_geo(self, pixel):
        if self.homography_matrix is None or self.geo_origin is None:
            return None

        homogeneous = self.homography_matrix @ np.array([pixel[0], pixel[1], 1.0], dtype=np.float64)
        if abs(homogeneous[2]) < 1e-9:
            return None

        east_m = homogeneous[0] / homogeneous[2]
        north_m = homogeneous[1] / homogeneous[2]
        latitude, longitude = self.local_to_geo(east_m, north_m)
        return {
            "pixel": [int(pixel[0]), int(pixel[1])],
            "east_m": float(east_m),
            "north_m": float(north_m),
            "latitude": float(latitude),
            "longitude": float(longitude),
        }

    def draw_rounded_rect(self, img, rect, color, radius=16, thickness=-1):
        x1, y1, x2, y2 = [int(value) for value in rect]
        width = max(1, x2 - x1)
        height = max(1, y2 - y1)
        radius = int(max(1, min(radius, width // 2, height // 2)))
        line_type = cv2.LINE_AA

        if thickness < 0:
            cv2.rectangle(img, (x1 + radius, y1), (x2 - radius, y2), color, -1, line_type)
            cv2.rectangle(img, (x1, y1 + radius), (x2, y2 - radius), color, -1, line_type)
            for center in (
                (x1 + radius, y1 + radius),
                (x2 - radius, y1 + radius),
                (x1 + radius, y2 - radius),
                (x2 - radius, y2 - radius),
            ):
                cv2.circle(img, center, radius, color, -1, line_type)
            return

        cv2.line(img, (x1 + radius, y1), (x2 - radius, y1), color, thickness, line_type)
        cv2.line(img, (x1 + radius, y2), (x2 - radius, y2), color, thickness, line_type)
        cv2.line(img, (x1, y1 + radius), (x1, y2 - radius), color, thickness, line_type)
        cv2.line(img, (x2, y1 + radius), (x2, y2 - radius), color, thickness, line_type)
        cv2.ellipse(img, (x1 + radius, y1 + radius), (radius, radius), 180, 0, 90, color, thickness, line_type)
        cv2.ellipse(img, (x2 - radius, y1 + radius), (radius, radius), 270, 0, 90, color, thickness, line_type)
        cv2.ellipse(img, (x1 + radius, y2 - radius), (radius, radius), 90, 0, 90, color, thickness, line_type)
        cv2.ellipse(img, (x2 - radius, y2 - radius), (radius, radius), 0, 0, 90, color, thickness, line_type)

    def draw_shadow(self, img, rect, radius=18, offset=4, alpha=0.22):
        overlay = img.copy()
        x1, y1, x2, y2 = rect
        self.draw_rounded_rect(overlay, (x1, y1 + offset, x2, y2 + offset), COLOR_SHADOW, radius, -1)
        cv2.addWeighted(overlay, alpha, img, 1 - alpha, 0, img)

    def draw_panel(self, img, rect, fill_color, border_color=None, alpha=0.9, radius=18, shadow=False):
        if shadow:
            self.draw_shadow(img, rect, radius=radius)

        overlay = img.copy()
        self.draw_rounded_rect(overlay, rect, fill_color, radius, -1)
        cv2.addWeighted(overlay, alpha, img, 1 - alpha, 0, img)

        if border_color is not None:
            self.draw_rounded_rect(img, rect, border_color, radius, 1)

    def draw_button(self, img, rect, text, fill_color, border_color, text_color):
        self.draw_panel(img, rect, fill_color, border_color, alpha=0.95, radius=16, shadow=True)
        font = cv2.FONT_HERSHEY_SIMPLEX
        scale = self.get_adaptive_font_scale(text, rect[2] - rect[0] - 12, rect[3] - rect[1] - 10, font=font, max_scale=0.62)
        (text_w, text_h), _ = cv2.getTextSize(text, font, scale, 1)
        text_x = rect[0] + (rect[2] - rect[0] - text_w) // 2
        text_y = rect[1] + (rect[3] - rect[1] + text_h) // 2 - 2
        cv2.putText(img, text, (text_x, text_y), font, scale, text_color, 1, cv2.LINE_AA)

    def draw_header_chip(self, img, text, right_x, top_y, accent_color):
        font = cv2.FONT_HERSHEY_SIMPLEX
        scale = 0.47
        thickness = 1
        (text_w, text_h), baseline = cv2.getTextSize(text, font, scale, thickness)
        chip_w = text_w + 22
        chip_h = text_h + baseline + 12
        rect = (right_x - chip_w, top_y, right_x, top_y + chip_h)

        self.draw_panel(img, rect, COLOR_SURFACE_ALT, accent_color, alpha=0.95, radius=12)
        text_x = rect[0] + (chip_w - text_w) // 2
        text_y = rect[1] + (chip_h + text_h) // 2 - 2
        cv2.putText(img, text, (text_x, text_y), font, scale, COLOR_TEXT, thickness, cv2.LINE_AA)

    def draw_marker_chip(self, img, top_left, lines, accent_color, max_width=250):
        font = cv2.FONT_HERSHEY_SIMPLEX
        scales = [0.44, 0.42, 0.42]
        thickness = 1
        rendered = []
        width = 0
        height = 14

        for index, line in enumerate(lines):
            scale = scales[min(index, len(scales) - 1)]
            (text_w, text_h), baseline = cv2.getTextSize(line, font, scale, thickness)
            rendered.append((line, scale, text_w, text_h, baseline))
            width = max(width, text_w)
            height += text_h + baseline + 6

        chip_w = min(max_width, width + 20)
        chip_h = height
        x1, y1 = int(top_left[0]), int(top_left[1])
        x2 = x1 + chip_w
        y2 = y1 + chip_h

        self.draw_panel(img, (x1, y1, x2, y2), COLOR_SURFACE, accent_color, alpha=0.92, radius=12)
        text_y = y1 + 18
        for line, scale, text_w, text_h, baseline in rendered:
            cv2.putText(img, line, (x1 + 10, text_y), font, scale, COLOR_TEXT, thickness, cv2.LINE_AA)
            text_y += text_h + baseline + 6

    def draw_connection_lines(self, canvas):
        if len(self.calibration_points) < 2:
            return

        points = np.array([self.get_scaled_point(point["image"]) for point in self.calibration_points], dtype=np.int32).reshape((-1, 1, 2))
        cv2.polylines(canvas, [points], len(self.calibration_points) == REQUIRED_HOMOGRAPHY_POINTS, COLOR_CALIBRATION_BORDER, 2, cv2.LINE_AA)

    def draw_calibration_points(self, canvas):
        self.draw_connection_lines(canvas)

        for point in self.calibration_points:
            scaled_point = self.get_scaled_point(point["image"])
            marker_color = COLOR_READY if self.homography_matrix is not None else COLOR_CALIBRATION_BORDER
            marker_fill = COLOR_READY_FILL if self.homography_matrix is not None else COLOR_CALIBRATION_FILL

            cv2.circle(canvas, scaled_point, 13, marker_fill, -1, cv2.LINE_AA)
            cv2.circle(canvas, scaled_point, 13, marker_color, 2, cv2.LINE_AA)
            cv2.putText(canvas, point["id"], (scaled_point[0] - 11, scaled_point[1] + 5), cv2.FONT_HERSHEY_SIMPLEX, 0.46, COLOR_TEXT, 1, cv2.LINE_AA)

            lines = [point["id"], f"Lat {point['latitude']:.6f}", f"Lon {point['longitude']:.6f}"]
            chip_x = min(self.gui_w - 260, scaled_point[0] + 16)
            chip_y = max(16, scaled_point[1] - 18)
            self.draw_marker_chip(canvas, (chip_x, chip_y), lines, marker_color)

    def draw_preview_projection(self, canvas):
        if not self.preview_projection:
            return

        scaled_point = self.get_scaled_point(self.preview_projection["pixel"])
        cv2.circle(canvas, scaled_point, 9, COLOR_PREVIEW_FILL, -1, cv2.LINE_AA)
        cv2.circle(canvas, scaled_point, 9, COLOR_PREVIEW, 2, cv2.LINE_AA)
        cv2.line(canvas, (scaled_point[0] - 18, scaled_point[1]), (scaled_point[0] + 18, scaled_point[1]), COLOR_PREVIEW, 1, cv2.LINE_AA)
        cv2.line(canvas, (scaled_point[0], scaled_point[1] - 18), (scaled_point[0], scaled_point[1] + 18), COLOR_PREVIEW, 1, cv2.LINE_AA)

        lines = ["Preview GPS", f"Lat {self.preview_projection['latitude']:.6f}", f"Lon {self.preview_projection['longitude']:.6f}"]
        chip_x = max(18, min(self.gui_w - 260, scaled_point[0] + 18))
        chip_y = max(18, scaled_point[1] - 18)
        self.draw_marker_chip(canvas, (chip_x, chip_y), lines, COLOR_PREVIEW)

    def get_status_chip_text(self):
        if self.roi_edit_mode:
            return "ROI Editing"
        if len(self.roi_points) >= 3 and self.homography_matrix is not None:
            return "ROI Ready"
        if self.homography_matrix is not None:
            return "Homography Ready"
        return f"Anchor {len(self.calibration_points)}/{REQUIRED_HOMOGRAPHY_POINTS}"

    def get_primary_hint(self):
        if self.roi_edit_mode:
            return "ROI mode is on. Click around the zone where detections are allowed."
        if len(self.calibration_points) < REQUIRED_HOMOGRAPHY_POINTS:
            next_point = len(self.calibration_points) + 1
            return f"Click anchor P{next_point} on the waterline, then enter its GPS coordinates."
        if len(self.roi_points) >= 3:
            return "ROI masking is ready. Click anywhere on the water plane to preview mapped GPS."
        return "Homography is ready. Click anywhere on the water plane to preview its mapped GPS."

    def get_secondary_hint(self):
        if self.roi_edit_mode:
            return "Use Undo for the last ROI point, click ROI again when finished, or Reset to clear everything."
        if len(self.calibration_points) < REQUIRED_HOMOGRAPHY_POINTS:
            return "Keep the anchor order consistent around the scene. Use the mouse wheel or scrollbar if the toolbar is below the screen."
        if len(self.roi_points) >= 3:
            return "Runtime masking will keep detections whose bottom-center anchor stays inside the ROI polygon."
        return "Use ROI to outline the allowed zone, Undo to remove the last anchor, or Reset to start again."

    def get_connection_summary(self):
        display_name = self.connection_meta.get("display_name") or "Connected Camera"
        camera_ip = self.connection_meta.get("camera_ip")
        return f"{display_name} | {camera_ip}" if camera_ip else display_name

    def draw_header(self, canvas):
        self.draw_panel(canvas, self.header_rect, COLOR_SURFACE, COLOR_BORDER, alpha=0.9, radius=22, shadow=True)
        x1, y1, x2, y2 = self.header_rect
        accent = COLOR_READY if self.homography_matrix is not None else COLOR_CALIBRATION_BORDER

        cv2.circle(canvas, (x1 + 24, y1 + 29), 5, accent, -1, cv2.LINE_AA)
        cv2.putText(canvas, "Homography Configurator", (x1 + 38, y1 + 34), cv2.FONT_HERSHEY_SIMPLEX, 0.72, COLOR_TEXT, 2, cv2.LINE_AA)
        cv2.putText(canvas, self.get_connection_summary(), (x1 + 20, y1 + 63), cv2.FONT_HERSHEY_SIMPLEX, 0.5, COLOR_TEXT_MUTED, 1, cv2.LINE_AA)

        if self.homography_matrix is None:
            summary = f"{len(self.calibration_points)}/{REQUIRED_HOMOGRAPHY_POINTS} anchors saved | Click the boat waterline for each reference point"
        else:
            summary = "4/4 anchors saved | Calibration matrix computed and ready for runtime use"
            if self.roi_edit_mode:
                summary += f" | ROI editing {len(self.roi_points)} point(s)"
            elif len(self.roi_points) >= 3:
                summary += f" | ROI ready with {len(self.roi_points)} point(s)"

        cv2.putText(canvas, summary, (x1 + 20, y1 + 89), cv2.FONT_HERSHEY_SIMPLEX, 0.48, COLOR_TEXT, 1, cv2.LINE_AA)
        self.draw_header_chip(canvas, self.get_status_chip_text(), x2 - 16, y1 + 14, accent)

    def draw_toolbar(self, canvas):
        self.draw_panel(canvas, self.toolbar_rect, COLOR_SURFACE, COLOR_BORDER, alpha=0.94, radius=24, shadow=True)
        self.draw_button(canvas, self.buttons["save"], "Save", COLOR_SUCCESS, COLOR_SUCCESS, COLOR_TEXT)
        roi_fill = COLOR_PREVIEW_FILL if self.roi_edit_mode else COLOR_SURFACE_ALT
        roi_border = COLOR_PREVIEW if self.roi_edit_mode else COLOR_BORDER
        self.draw_button(canvas, self.buttons["roi"], "ROI On" if self.roi_edit_mode else "ROI", roi_fill, roi_border, COLOR_TEXT)
        self.draw_button(canvas, self.buttons["undo"], "Undo", COLOR_SURFACE_ALT, COLOR_BORDER, COLOR_TEXT)
        self.draw_button(canvas, self.buttons["reset"], "Reset", COLOR_SURFACE_ALT, COLOR_WARNING, COLOR_TEXT)
        self.draw_button(canvas, self.buttons["quit"], "Quit", COLOR_SURFACE_ALT, COLOR_DANGER, COLOR_TEXT)

        hint_left = self.buttons["reset"][2] + 18
        hint_right = self.buttons["quit"][0] - 18
        available_width = hint_right - hint_left

        if available_width > 170:
            primary = self.get_primary_hint()
            secondary = self.get_secondary_hint()

            primary_scale = self.get_adaptive_font_scale(primary, available_width, 20, max_scale=0.56, min_scale=0.34)
            secondary_scale = self.get_adaptive_font_scale(secondary, available_width, 18, max_scale=0.46, min_scale=0.32)

            cv2.putText(canvas, primary, (hint_left, self.toolbar_rect[1] + 31), cv2.FONT_HERSHEY_SIMPLEX, primary_scale, COLOR_TEXT, 1, cv2.LINE_AA)
            cv2.putText(canvas, secondary, (hint_left, self.toolbar_rect[1] + 57), cv2.FONT_HERSHEY_SIMPLEX, secondary_scale, COLOR_TEXT_MUTED, 1, cv2.LINE_AA)

    def draw_roi_mask(self, canvas):
        if not self.roi_points:
            return

        scaled_points = np.array([self.get_scaled_point(point) for point in self.roi_points], dtype=np.int32)
        accent = COLOR_PREVIEW if self.roi_edit_mode else COLOR_READY
        fill = COLOR_PREVIEW_FILL if self.roi_edit_mode else COLOR_READY_FILL
        polyline = scaled_points.reshape((-1, 1, 2))

        if len(scaled_points) >= 3:
            overlay = canvas.copy()
            cv2.fillPoly(overlay, [polyline], fill)
            cv2.addWeighted(overlay, 0.16, canvas, 0.84, 0, canvas)
            cv2.polylines(canvas, [polyline], True, accent, 2, cv2.LINE_AA)
        elif len(scaled_points) >= 2:
            cv2.polylines(canvas, [polyline], False, accent, 2, cv2.LINE_AA)

        for index, point in enumerate(scaled_points, start=1):
            cv2.circle(canvas, tuple(point), 10, fill, -1, cv2.LINE_AA)
            cv2.circle(canvas, tuple(point), 10, accent, 2, cv2.LINE_AA)
            cv2.putText(canvas, f"R{index}", (point[0] - 11, point[1] + 5), cv2.FONT_HERSHEY_SIMPLEX, 0.42, COLOR_TEXT, 1, cv2.LINE_AA)

    def extract_viewport(self, canvas):
        self.clamp_scroll_offset()
        top = self.scroll_offset_y
        bottom = min(canvas.shape[0], top + self.viewport_h)
        return canvas[top:bottom, :].copy()

    def draw_vertical_scrollbar(self, canvas):
        track = self.get_scrollbar_track_rect()
        thumb = self.get_scrollbar_thumb_rect()
        if track is None or thumb is None:
            return

        overlay = canvas.copy()
        cv2.rectangle(overlay, (track[0], track[1]), (track[2], track[3]), COLOR_SURFACE, -1, cv2.LINE_AA)
        cv2.addWeighted(overlay, 0.45, canvas, 0.55, 0, canvas)
        cv2.rectangle(canvas, (track[0], track[1]), (track[2], track[3]), COLOR_BORDER, 1, cv2.LINE_AA)
        cv2.rectangle(canvas, (thumb[0], thumb[1]), (thumb[2], thumb[3]), COLOR_READY_FILL, -1, cv2.LINE_AA)
        cv2.rectangle(canvas, (thumb[0], thumb[1]), (thumb[2], thumb[3]), COLOR_READY, 1, cv2.LINE_AA)

    def draw_toast(self, canvas):
        if not self.toast_message or time.time() >= self.toast_until:
            return

        font = cv2.FONT_HERSHEY_SIMPLEX
        scale = 0.56
        thickness = 1
        (text_w, text_h), baseline = cv2.getTextSize(self.toast_message, font, scale, thickness)
        padding_x = 16
        padding_y = 12
        box_w = text_w + padding_x * 2
        box_h = text_h + baseline + padding_y * 2
        canvas_h, canvas_w = canvas.shape[:2]
        x2 = canvas_w - 18
        y2 = canvas_h - 18
        rect = (x2 - box_w, y2 - box_h, x2, y2)

        self.draw_panel(canvas, rect, COLOR_SURFACE, self.toast_color, alpha=0.94, radius=16, shadow=True)
        text_x = rect[0] + padding_x
        text_y = rect[1] + padding_y + text_h
        cv2.putText(canvas, self.toast_message, (text_x, text_y), font, scale, COLOR_TEXT, thickness, cv2.LINE_AA)

    def draw_ui(self, frame):
        canvas = cv2.copyMakeBorder(frame, 0, UI_BAR_HEIGHT, 0, 0, cv2.BORDER_CONSTANT, value=COLOR_CANVAS_BG)
        overlay = canvas.copy()
        self.draw_panel(overlay, (0, 0, self.gui_w, self.gui_h), COLOR_CANVAS_BG, None, alpha=0.02, radius=0, shadow=False)
        cv2.addWeighted(overlay, 0.18, canvas, 0.82, 0, canvas)

        self.draw_roi_mask(canvas)
        self.draw_calibration_points(canvas)
        self.draw_preview_projection(canvas)
        self.draw_header(canvas)
        self.draw_toolbar(canvas)
        viewport = self.extract_viewport(canvas)
        self.draw_vertical_scrollbar(viewport)
        self.draw_toast(viewport)
        return viewport

    def save_config(self):
        if self.homography_matrix is None or len(self.calibration_points) < REQUIRED_HOMOGRAPHY_POINTS:
            messagebox.showerror("Incomplete Homography", "You need four calibration points before saving the homography setup.", parent=self.root)
            return
        if self.roi_points and len(self.roi_points) < 3:
            messagebox.showerror("Incomplete ROI", "ROI masking needs at least three ROI points or clear the ROI before saving.", parent=self.root)
            return

        reference_points = []
        for point in self.calibration_points:
            reference_points.append(
                {
                    "id": point["id"],
                    "image": {"x": int(point["image"][0]), "y": int(point["image"][1])},
                    "gps": {"latitude": float(point["latitude"]), "longitude": float(point["longitude"])},
                    "local_xy_m": {"east": float(point["local_xy_m"][0]), "north": float(point["local_xy_m"][1])},
                }
            )

        config = {
            "rtsp_url": self.rtsp_url,
            "connection": {
                "method": self.connection_method,
                "camera_ip": self.connection_meta.get("camera_ip", ""),
                "display_name": self.connection_meta.get("display_name", ""),
                "vendor": self.connection_meta.get("vendor", ""),
                "discovery_source": self.connection_meta.get("source", ""),
                "open_ports": self.connection_meta.get("ports", []),
            },
            "resolution": {"width": self.native_w, "height": self.native_h},
            "roi_mask": {
                "ready": len(self.roi_points) >= 3,
                "anchor_rule": "Keep detections whose bottom-center anchor falls inside this polygon.",
                "points": [{"x": int(point[0]), "y": int(point[1])} for point in self.roi_points],
            },
            "homography": {
                "ready": True,
                "required_points": REQUIRED_HOMOGRAPHY_POINTS,
                "calibration_mode": "four_point_planar_homography",
                "point_selection_note": "Use the visible boat waterline or equivalent water-plane anchor for each calibration point.",
                "runtime_reference_note": "During inference, transform the vessel bottom-center or waterline pixel into GPS coordinates with this matrix.",
                "origin_gps": {"latitude": float(self.geo_origin["latitude"]), "longitude": float(self.geo_origin["longitude"])},
                "reference_points": reference_points,
                "matrix_pixel_to_local_meters": self.homography_matrix.tolist(),
                "matrix_local_meters_to_pixel": self.inverse_homography_matrix.tolist(),
                "projection_units": {"x": "east_meters_from_origin", "y": "north_meters_from_origin"},
            },
        }

        try:
            with open(self.config_file_path, "w", encoding="utf-8") as file:
                json.dump(config, file, indent=4)
        except OSError as exc:
            messagebox.showerror("Save Error", f"Could not save configuration:\n{exc}", parent=self.root)
            return

        print(f"Config saved to {self.config_file_path}")
        self.show_toast(f"Saved homography to {os.path.basename(self.config_file_path)}", COLOR_SUCCESS)

    def run(self):
        if self.cancelled:
            return

        cv2.namedWindow(self.window_name, cv2.WINDOW_AUTOSIZE)
        cv2.setMouseCallback(self.window_name, self.mouse_callback)

        try:
            while self.running:
                if self.shutdown_requested:
                    break

                frame = cv2.resize(self.latest_frame, (self.gui_w, self.gui_h))
                cv2.imshow(self.window_name, self.draw_ui(frame))

                try:
                    if cv2.getWindowProperty(self.window_name, cv2.WND_PROP_VISIBLE) < 1:
                        self.request_shutdown()
                        break
                except cv2.error:
                    self.request_shutdown()
                    break

                key = cv2.waitKey(16) & 0xFF
                if key in (ord("q"), 27):
                    self.request_shutdown()
                    break
                if key in (ord("w"), ord("W")):
                    self.scroll_by(-SCROLL_STEP)
                if key in (ord("s"), ord("S")):
                    self.scroll_by(SCROLL_STEP)
        finally:
            self.request_shutdown()
            if self.owns_root:
                try:
                    self.root.destroy()
                except tk.TclError:
                    pass


if __name__ == "__main__":
    IntegratedConfigurator().run()
