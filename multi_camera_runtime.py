import importlib
import json
import math
import os
import queue
import subprocess
import sys
import threading
import time
import traceback
from datetime import datetime

import tkinter as tk
from tkinter import filedialog, messagebox, ttk


def get_app_base_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


PROJECT_ROOT = get_app_base_dir()
LOGS_DIR = os.path.join(PROJECT_ROOT, "logs")
DETECTIONS_DIR = os.path.join(PROJECT_ROOT, "detections")
ERROR_LOG_DIALOG_LIMIT = None
PACKAGE_INSTALL_ALIASES = {
    "cv2": "opencv-python",
    "PIL": "Pillow",
    "yaml": "PyYAML",
}


def ensure_logs_dir():
    os.makedirs(LOGS_DIR, exist_ok=True)
    return LOGS_DIR


def ensure_detections_dir(timestamp=None):
    capture_time = float(timestamp or time.time())
    dated_folder = datetime.fromtimestamp(capture_time).strftime("%Y-%m-%d")
    path = os.path.join(DETECTIONS_DIR, dated_folder)
    os.makedirs(path, exist_ok=True)
    return path


def list_log_files(limit=None):
    log_dir = ensure_logs_dir()
    paths = []
    try:
        names = sorted(
            os.listdir(log_dir),
            key=lambda name: os.path.getmtime(os.path.join(log_dir, name)),
            reverse=True,
        )
    except FileNotFoundError:
        return []

    for name in names:
        path = os.path.join(log_dir, name)
        if not os.path.isfile(path):
            continue
        try:
            size_kb = os.path.getsize(path) / 1024.0
            modified_at = datetime.fromtimestamp(os.path.getmtime(path)).strftime("%Y-%m-%d %H:%M:%S")
        except OSError:
            size_kb = 0.0
            modified_at = "unknown"
        paths.append({"name": name, "path": path, "size_kb": size_kb, "modified_at": modified_at})
        if limit is not None and len(paths) >= int(limit):
            break
    return paths


def format_log_listing(limit=ERROR_LOG_DIALOG_LIMIT):
    entries = list_log_files(limit=limit)
    if not entries:
        return f"Logs folder: {ensure_logs_dir()}\nNo log files found yet."

    lines = [f"Logs folder: {ensure_logs_dir()}", "Available logs:"]
    for entry in entries:
        lines.append(f"- {entry['name']} ({entry['size_kb']:.1f} KB, {entry['modified_at']})")
    return "\n".join(lines)


def sanitize_filename_component(value, fallback="runtime"):
    cleaned = "".join(char if char.isalnum() or char in ("-", "_") else "_" for char in str(value or "")).strip("_")
    return cleaned or fallback


def build_detection_artifact_paths(camera_name, timestamp=None, extension=".jpg"):
    capture_time = float(timestamp or time.time())
    date_dir = ensure_detections_dir(capture_time)
    timestamp_text = datetime.fromtimestamp(capture_time).strftime("%Y%m%d_%H%M%S_%f")
    safe_camera = sanitize_filename_component(camera_name, fallback="camera")
    base_name = f"{timestamp_text}_{safe_camera}"
    return (
        os.path.join(date_dir, f"{base_name}{extension}"),
        os.path.join(date_dir, f"{base_name}.json"),
    )


def build_log_path(prefix):
    safe_prefix = sanitize_filename_component(prefix, fallback="runtime")
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return os.path.join(ensure_logs_dir(), f"{timestamp}_{safe_prefix}.log")


def write_log_file(prefix, contents):
    path = build_log_path(prefix)
    with open(path, "w", encoding="utf-8") as file:
        file.write(contents.rstrip() + "\n")
    return path


def write_error_log(title, summary, exc=None, context=None, prefix="error"):
    sections = [
        f"Title: {title}",
        f"Timestamp: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        "",
        "Summary:",
        summary,
    ]
    if context:
        sections.extend(["", "Context:", context])
    if exc is not None:
        traceback_text = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)).rstrip()
        sections.extend(["", "Exception:", f"{exc.__class__.__name__}: {exc}", "", "Traceback:", traceback_text])
    return write_log_file(prefix, "\n".join(sections))


def resolve_package_name(name):
    normalized = str(name or "").split(".", 1)[0]
    return PACKAGE_INSTALL_ALIASES.get(normalized, normalized)


def install_missing_package(package_name, logger=None):
    if getattr(sys, "frozen", False):
        raise RuntimeError(
            f"Missing package `{package_name}` inside the packaged executable. "
            "Rebuild the EXE with that dependency bundled instead of trying to install it at runtime."
        )

    command = [sys.executable, "-m", "pip", "install", package_name]
    start_message = f"Missing package `{package_name}` detected. Attempting automatic install..."
    if logger is not None:
        logger(start_message, "Installing missing package...")
    else:
        print(start_message)

    try:
        result = subprocess.run(
            command,
            cwd=PROJECT_ROOT,
            capture_output=True,
            text=True,
            check=False,
            timeout=900,
        )
    except Exception as exc:
        log_path = write_error_log(
            "Automatic Package Install Failed",
            f"Could not launch pip to install `{package_name}`.",
            exc=exc,
            context=f"Command: {' '.join(command)}",
            prefix=f"pip_install_{package_name.replace('-', '_')}",
        )
        raise RuntimeError(f"Automatic install failed for `{package_name}`. See log: {log_path}") from exc

    install_report = "\n".join(
        [
            f"Package: {package_name}",
            f"Command: {' '.join(command)}",
            f"Return code: {result.returncode}",
            "",
            "STDOUT:",
            result.stdout or "(no stdout)",
            "",
            "STDERR:",
            result.stderr or "(no stderr)",
        ]
    )
    log_path = write_log_file(f"pip_install_{package_name.replace('-', '_')}", install_report)
    if result.returncode != 0:
        raise RuntimeError(f"Automatic install failed for `{package_name}`. See log: {log_path}")

    if logger is not None:
        logger(f"Installed missing package `{package_name}` successfully. Log saved to {log_path}", "Dependency installed.")
    return log_path


def import_or_install_dependency(module_name, package_name=None, logger=None, attribute=None):
    package_name = package_name or module_name
    try:
        module = importlib.import_module(module_name)
    except ModuleNotFoundError as exc:
        missing_name = getattr(exc, "name", None)
        target_package = resolve_package_name(missing_name or package_name)
        install_log = install_missing_package(target_package, logger=logger)
        if logger is not None:
            logger(f"Install log saved to {install_log}", "Dependency ready.")
        module = importlib.import_module(module_name)
    return getattr(module, attribute) if attribute else module


cv2 = import_or_install_dependency("cv2", "opencv-python")
np = import_or_install_dependency("numpy", "numpy")

from configurator import (
    COLOR_BORDER,
    COLOR_CANVAS_BG,
    COLOR_READY,
    COLOR_READY_FILL,
    COLOR_SURFACE,
    COLOR_SURFACE_ALT,
    COLOR_TEXT,
    COLOR_TEXT_MUTED,
    CONNECT_ACTIVITY_TIMEOUT_SECONDS,
    DEFAULT_RTSP,
    EARTH_RADIUS_METERS,
    IntegratedConfigurator,
    RTSP_OPEN_TIMEOUT_MSEC,
    RTSP_READ_TIMEOUT_MSEC,
    SCAN_ACTIVITY_TIMEOUT_SECONDS,
    TK_BG,
    TK_BORDER,
    TK_CARD,
    TK_FIELD,
    TK_TEXT,
    hex_to_bgr,
)

DEFAULT_CONFIDENCE_THRESHOLD = 0.80
DEFAULT_NMS_THRESHOLD = 0.45
DEFAULT_SNAPSHOT_INTERVAL_SECONDS = 10.0
DETECTION_IMAGE_EXTENSION = ".jpg"
YOLOV2_COCO_ANCHORS = np.array(
    [[0.57273, 0.677385], [1.87446, 2.06253], [3.33843, 5.47434], [7.88282, 3.52778], [9.77052, 9.16828]],
    dtype=np.float32,
)
YOLOV2_VOC_ANCHORS = np.array(
    [[1.08, 1.19], [3.42, 4.41], [6.63, 11.38], [9.42, 5.11], [16.62, 10.52]],
    dtype=np.float32,
)
YOLOV3_ANCHORS = np.array(
    [[10, 14], [23, 27], [37, 58], [81, 82], [135, 169], [344, 319]],
    dtype=np.float32,
)
YOLOV3_FULL_ANCHORS = np.array(
    [[10, 13], [16, 30], [33, 23], [30, 61], [62, 45], [59, 119], [116, 90], [156, 198], [373, 326]],
    dtype=np.float32,
)


def color_for_detection_class(class_id):
    palette = [
        hex_to_bgr("22C55E"),
        hex_to_bgr("38BDF8"),
        hex_to_bgr("F59E0B"),
        hex_to_bgr("F97316"),
        hex_to_bgr("E879F9"),
        hex_to_bgr("FB7185"),
        hex_to_bgr("A3E635"),
        hex_to_bgr("2DD4BF"),
    ]
    return palette[int(class_id) % len(palette)]


def format_detection_coordinates(detection):
    geo = detection.get("geo")
    if isinstance(geo, dict) and geo.get("latitude") is not None and geo.get("longitude") is not None:
        return f"{float(geo['latitude']):.6f}, {float(geo['longitude']):.6f}"

    anchor = detection.get("anchor_pixel") or detection.get("roi_anchor_pixel")
    if isinstance(anchor, dict) and anchor.get("x") is not None and anchor.get("y") is not None:
        return f"pixel {int(round(float(anchor['x'])))}, {int(round(float(anchor['y'])))}"

    return "coordinates unavailable"


class RuntimeModelBackend:
    def __init__(self, model_path, model, input_width, input_height, class_names):
        self.path = model_path
        self.model = model
        self.input_width = int(input_width)
        self.input_height = int(input_height)
        self.input_channels = 3
        self.decoder_mode = "ultralytics_pt"
        self.predict_lock = threading.Lock()
        self.class_names = class_names
        self.num_classes = len(class_names)

    @classmethod
    def load(cls, model_path, logger):
        logger(f"Preparing inference backend for: {model_path}")
        logger("Importing Ultralytics / PyTorch runtime...", "Importing inference runtime...")
        try:
            YOLO = import_or_install_dependency("ultralytics", "ultralytics", logger=logger, attribute="YOLO")
        except Exception as exc:
            raise ImportError(f"{cls.build_backend_error_message()}\n\n{exc}") from exc

        logger("Opening the .pt model for real inference...", "Loading inference model...")
        model = YOLO(model_path)
        input_size = model.overrides.get("imgsz", 640)
        if isinstance(input_size, (list, tuple)):
            if len(input_size) >= 2:
                input_height, input_width = int(input_size[0]), int(input_size[1])
            else:
                input_height = input_width = int(input_size[0])
        else:
            input_height = input_width = int(input_size)

        names = getattr(model, "names", None) or {}
        if isinstance(names, dict):
            max_index = max(names.keys(), default=-1)
            class_names = [str(names.get(index, f"class_{index}")) for index in range(max_index + 1)]
        elif isinstance(names, (list, tuple)):
            class_names = [str(name) for name in names]
        else:
            class_names = []

        backend = cls(model_path, model, input_width, input_height, class_names)
        logger(
            f"Runtime model ready. Input {backend.input_width}x{backend.input_height} | decoder {backend.decoder_mode} | classes {backend.num_classes}",
            "Inference ready.",
        )
        return backend

    @staticmethod
    def build_backend_error_message():
        return (
            f"No compatible Ultralytics / PyTorch inference backend is available in this Python environment "
            f"(Python {sys.version_info.major}.{sys.version_info.minor}). Automatic install is attempted first when the package is missing. "
            "If it still fails, install Ultralytics in the same interpreter that runs `py multi_camera_runtime.py`. "
            "Typical command: `py -m pip install -U ultralytics`."
        )

    @staticmethod
    def normalize_shapes(raw_shape):
        if isinstance(raw_shape, list):
            return [tuple(shape) for shape in raw_shape]
        return [tuple(raw_shape)]

    @staticmethod
    def parse_input_shape(input_shape):
        if isinstance(input_shape, list):
            input_shape = input_shape[0]
        if len(input_shape) != 4:
            raise ValueError(f"Unsupported input shape: {input_shape}")
        _, height, width, channels = input_shape
        if height is None or width is None:
            raise ValueError("The model input shape must define a fixed height and width.")
        channels = 3 if channels in (None, 0) else int(channels)
        return int(height), int(width), channels

    @classmethod
    def inspect_decoder(cls, output_shapes):
        if all(len(shape) == 4 for shape in output_shapes):
            if len(output_shapes) >= 2:
                channel_count = output_shapes[0][-1]
                if channel_count and channel_count % 3 == 0:
                    num_classes = (channel_count // 3) - 5
                    if num_classes > 0:
                        if len(output_shapes) == 2:
                            return "yolov3_tiny", num_classes, [YOLOV3_ANCHORS[3:], YOLOV3_ANCHORS[:3]]
                        if len(output_shapes) == 3:
                            return "yolov3", num_classes, [YOLOV3_FULL_ANCHORS[6:], YOLOV3_FULL_ANCHORS[3:6], YOLOV3_FULL_ANCHORS[:3]]
                        return "yolov3", num_classes, [YOLOV3_ANCHORS[3:], YOLOV3_ANCHORS[:3]]

            channel_count = output_shapes[0][-1]
            if channel_count:
                valid_three = channel_count % 3 == 0 and ((channel_count // 3) - 5) > 0
                valid_five = channel_count % 5 == 0 and ((channel_count // 5) - 5) > 0
                classes_three = (channel_count // 3) - 5 if valid_three else None
                classes_five = (channel_count // 5) - 5 if valid_five else None

                if valid_three and classes_three in (20, 80) and (not valid_five or classes_five not in (20, 80)):
                    return "yolo_single", classes_three, [YOLOV3_ANCHORS[3:]]
                if valid_five and classes_five in (1, 20, 80):
                    anchors = YOLOV2_VOC_ANCHORS if classes_five <= 20 else YOLOV2_COCO_ANCHORS
                    return "yolov2", classes_five, [anchors]
                if valid_three:
                    return "yolo_single", classes_three, [YOLOV3_ANCHORS[3:]]
                if valid_five:
                    anchors = YOLOV2_VOC_ANCHORS if classes_five <= 20 else YOLOV2_COCO_ANCHORS
                    return "yolov2", classes_five, [anchors]

        if len(output_shapes) == 1 and len(output_shapes[0]) in (2, 3):
            last_dim = output_shapes[0][-1]
            if last_dim and last_dim >= 6:
                return "boxes", max(1, last_dim - 5), []

        raise ValueError(f"Unsupported model output shape(s): {output_shapes}")

    @staticmethod
    def sigmoid(values):
        return 1.0 / (1.0 + np.exp(-values))

    @staticmethod
    def softmax(values, axis=-1):
        shifted = values - np.max(values, axis=axis, keepdims=True)
        exponent = np.exp(shifted)
        return exponent / np.maximum(np.sum(exponent, axis=axis, keepdims=True), 1e-9)

    def preprocess_frame(self, frame):
        original_h, original_w = frame.shape[:2]
        scale = min(self.input_width / original_w, self.input_height / original_h)
        resized_w = max(1, int(original_w * scale))
        resized_h = max(1, int(original_h * scale))
        resized = cv2.resize(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB), (resized_w, resized_h))

        canvas = np.zeros((self.input_height, self.input_width, 3), dtype=np.uint8)
        pad_x = (self.input_width - resized_w) // 2
        pad_y = (self.input_height - resized_h) // 2
        canvas[pad_y:pad_y + resized_h, pad_x:pad_x + resized_w] = resized

        batch = canvas.astype(np.float32) / 255.0
        batch = np.expand_dims(batch, axis=0)
        meta = {
            "scale": scale,
            "pad_x": pad_x,
            "pad_y": pad_y,
            "original_w": original_w,
            "original_h": original_h,
        }
        return batch, meta

    def run_model(self, batch):
        with self.predict_lock:
            try:
                outputs = self.model(batch, training=False)
            except Exception:
                outputs = self.model.predict(batch, verbose=0)

        if isinstance(outputs, (list, tuple)):
            converted = []
            for output in outputs:
                converted.append(output.numpy() if hasattr(output, "numpy") else np.array(output))
            return converted
        return [outputs.numpy() if hasattr(outputs, "numpy") else np.array(outputs)]

    def infer(self, frame, confidence_threshold=DEFAULT_CONFIDENCE_THRESHOLD, nms_threshold=DEFAULT_NMS_THRESHOLD):
        with self.predict_lock:
            results = self.model.predict(
                source=frame,
                imgsz=max(self.input_width, self.input_height),
                conf=confidence_threshold,
                iou=nms_threshold,
                verbose=False,
            )

        if not results:
            return []

        result = results[0]
        boxes = getattr(result, "boxes", None)
        if boxes is None or len(boxes) == 0:
            return []

        xyxy = boxes.xyxy.cpu().numpy() if hasattr(boxes.xyxy, "cpu") else np.array(boxes.xyxy)
        confidences = boxes.conf.cpu().numpy() if hasattr(boxes.conf, "cpu") else np.array(boxes.conf)
        class_ids = boxes.cls.cpu().numpy().astype(int) if hasattr(boxes.cls, "cpu") else np.array(boxes.cls, dtype=int)

        detections = []
        for bbox, score, class_id in zip(xyxy, confidences, class_ids):
            x1, y1, x2, y2 = [int(round(value)) for value in bbox.tolist()]
            clipped_bbox = self.clip_bbox((x1, y1, x2, y2), frame.shape[1], frame.shape[0])
            if clipped_bbox is None:
                continue
            detections.append(self.make_detection(clipped_bbox, float(score), int(class_id)))

        return detections

    def decode_yolo_outputs(self, outputs, meta, confidence_threshold):
        detections = []

        for output_index, output in enumerate(outputs):
            if output.ndim != 4:
                continue

            feature_map = output[0]
            grid_h, grid_w, channels = feature_map.shape
            anchors = self.anchor_sets[min(output_index, len(self.anchor_sets) - 1)]
            anchors_per_scale = len(anchors)
            expected = anchors_per_scale * (5 + self.num_classes)
            if channels != expected:
                continue

            prediction = feature_map.reshape((grid_h, grid_w, anchors_per_scale, 5 + self.num_classes))
            class_logits = prediction[..., 5:]
            class_probs = self.softmax(class_logits, axis=-1) if self.decoder_mode == "yolov2" else self.sigmoid(class_logits)
            objectness = self.sigmoid(prediction[..., 4])

            grid_x = np.arange(grid_w, dtype=np.float32).reshape((1, grid_w, 1))
            grid_y = np.arange(grid_h, dtype=np.float32).reshape((grid_h, 1, 1))

            center_x = (self.sigmoid(prediction[..., 0]) + grid_x) / max(grid_w, 1)
            center_y = (self.sigmoid(prediction[..., 1]) + grid_y) / max(grid_h, 1)

            if self.decoder_mode == "yolov2":
                anchor_w = anchors[:, 0].reshape((1, 1, anchors_per_scale))
                anchor_h = anchors[:, 1].reshape((1, 1, anchors_per_scale))
                width = (np.exp(np.clip(prediction[..., 2], -10, 10)) * anchor_w) / max(grid_w, 1)
                height = (np.exp(np.clip(prediction[..., 3], -10, 10)) * anchor_h) / max(grid_h, 1)
            else:
                anchor_w = anchors[:, 0].reshape((1, 1, anchors_per_scale))
                anchor_h = anchors[:, 1].reshape((1, 1, anchors_per_scale))
                width = (np.exp(np.clip(prediction[..., 2], -10, 10)) * anchor_w) / max(self.input_width, 1)
                height = (np.exp(np.clip(prediction[..., 3], -10, 10)) * anchor_h) / max(self.input_height, 1)

            best_class = np.argmax(class_probs, axis=-1)
            best_prob = np.max(class_probs, axis=-1)
            scores = objectness * best_prob

            mask = scores >= confidence_threshold
            indices = np.argwhere(mask)
            for grid_row, grid_col, anchor_index in indices:
                class_id = int(best_class[grid_row, grid_col, anchor_index])
                score = float(scores[grid_row, grid_col, anchor_index])
                bbox = self.normalized_box_to_original(
                    center_x[grid_row, grid_col, anchor_index],
                    center_y[grid_row, grid_col, anchor_index],
                    width[grid_row, grid_col, anchor_index],
                    height[grid_row, grid_col, anchor_index],
                    meta,
                )
                if bbox is None:
                    continue
                detections.append(self.make_detection(bbox, score, class_id))

        return detections

    def decode_box_output(self, output, meta, confidence_threshold):
        raw = np.squeeze(output)
        if raw.ndim == 1:
            raw = np.expand_dims(raw, axis=0)
        if raw.ndim != 2 or raw.shape[-1] < 6:
            return []

        detections = []
        for row in raw:
            row = np.asarray(row, dtype=np.float32)
            if not np.all(np.isfinite(row)):
                continue

            coords = row[:4]
            objectness = float(row[4])
            if row.shape[0] > 6:
                class_scores = row[5:]
                class_id = int(np.argmax(class_scores))
                class_prob = float(np.max(class_scores))
            else:
                class_id = int(max(0, row[5]))
                class_prob = 1.0

            score = objectness * class_prob
            if score < confidence_threshold:
                continue

            if np.max(coords) <= 1.5:
                x1, y1, x2, y2 = coords
                if x2 <= x1 or y2 <= y1:
                    cx, cy, bw, bh = coords
                    x1 = cx - (bw * 0.5)
                    y1 = cy - (bh * 0.5)
                    x2 = cx + (bw * 0.5)
                    y2 = cy + (bh * 0.5)
                bbox = self.undo_letterbox(
                    x1 * self.input_width,
                    y1 * self.input_height,
                    x2 * self.input_width,
                    y2 * self.input_height,
                    meta,
                )
            else:
                x1, y1, x2, y2 = coords
                if x2 <= x1 or y2 <= y1:
                    cx, cy, bw, bh = coords
                    x1 = cx - (bw * 0.5)
                    y1 = cy - (bh * 0.5)
                    x2 = cx + (bw * 0.5)
                    y2 = cy + (bh * 0.5)
                bbox = self.clip_bbox((int(x1), int(y1), int(x2), int(y2)), meta["original_w"], meta["original_h"])

            if bbox is None:
                continue
            detections.append(self.make_detection(bbox, score, class_id))

        return detections

    def normalized_box_to_original(self, cx, cy, bw, bh, meta):
        x1 = (cx - (bw * 0.5)) * self.input_width
        y1 = (cy - (bh * 0.5)) * self.input_height
        x2 = (cx + (bw * 0.5)) * self.input_width
        y2 = (cy + (bh * 0.5)) * self.input_height
        return self.undo_letterbox(x1, y1, x2, y2, meta)

    def undo_letterbox(self, x1, y1, x2, y2, meta):
        scale = max(meta["scale"], 1e-9)
        pad_x = meta["pad_x"]
        pad_y = meta["pad_y"]

        x1 = (x1 - pad_x) / scale
        y1 = (y1 - pad_y) / scale
        x2 = (x2 - pad_x) / scale
        y2 = (y2 - pad_y) / scale
        return self.clip_bbox((int(round(x1)), int(round(y1)), int(round(x2)), int(round(y2))), meta["original_w"], meta["original_h"])

    @staticmethod
    def clip_bbox(bbox, width, height):
        x1, y1, x2, y2 = bbox
        x1 = max(0, min(int(width) - 1, x1))
        y1 = max(0, min(int(height) - 1, y1))
        x2 = max(0, min(int(width) - 1, x2))
        y2 = max(0, min(int(height) - 1, y2))
        if x2 <= x1 or y2 <= y1:
            return None
        return x1, y1, x2, y2

    def make_detection(self, bbox, score, class_id):
        label = self.class_names[class_id] if 0 <= class_id < len(self.class_names) else f"class_{class_id}"
        return {"bbox": bbox, "score": float(score), "class_id": int(class_id), "label": label}

    @staticmethod
    def apply_nms(detections, nms_threshold):
        if not detections:
            return []

        kept = []
        class_ids = sorted(set(int(detection["class_id"]) for detection in detections))
        for class_id in class_ids:
            class_detections = [detection for detection in detections if int(detection["class_id"]) == class_id]
            boxes = []
            scores = []
            for detection in class_detections:
                x1, y1, x2, y2 = detection["bbox"]
                boxes.append([x1, y1, x2 - x1, y2 - y1])
                scores.append(float(detection["score"]))

            indices = cv2.dnn.NMSBoxes(boxes, scores, DEFAULT_CONFIDENCE_THRESHOLD, nms_threshold)
            if len(indices) == 0:
                continue

            for index in np.array(indices).reshape(-1):
                kept.append(class_detections[int(index)])

        kept.sort(key=lambda detection: float(detection["score"]), reverse=True)
        return kept


class CameraStreamWorker:
    def __init__(self, camera_spec, inference_backend=None):
        self.camera_spec = camera_spec
        self.inference_backend = inference_backend
        self.stop_event = threading.Event()
        self.thread = None
        self.inference_thread = None
        self.capture = None
        self.lock = threading.Lock()
        self.latest_frame = None
        self.last_frame_at = 0.0
        self.last_shape = None
        self.frame_index = 0
        self.latest_snapshot_frame = None
        self.last_snapshot_at = 0.0
        self.latest_detections = []
        self.last_inference_at = 0.0
        self.inference_status = "Inference disabled" if inference_backend is None else "Waiting for first photo"
        self.last_logged_inference_error = ""
        self.last_logged_detection_save_error = ""
        self.status = "Waiting to start"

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

    def set_status(self, text):
        with self.lock:
            self.status = text

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.thread = threading.Thread(target=self.loop, daemon=True)
        self.thread.start()
        if self.inference_backend is not None:
            self.inference_thread = threading.Thread(target=self.inference_loop, daemon=True)
            self.inference_thread.start()

    def loop(self):
        reconnect_delay_seconds = 2.0
        live_preview_enabled = bool(self.camera_spec.get("live_preview_enabled"))

        while not self.stop_event.is_set():
            if not live_preview_enabled:
                self.set_status("Taking photo...")
                frame = self.capture_snapshot_frame()
                if frame is None:
                    self.set_status("Photo capture failed - retrying")
                    self.stop_event.wait(reconnect_delay_seconds)
                    continue

                with self.lock:
                    self.latest_frame = frame.copy()
                    self.last_frame_at = time.time()
                    self.last_shape = frame.shape[:2]
                    self.frame_index += 1
                    self.status = "Photo mode"

                self.stop_event.wait(DEFAULT_SNAPSHOT_INTERVAL_SECONDS)
                continue

            self.set_status("Connecting...")
            capture = self.create_video_capture(self.camera_spec["rtsp_url"])
            self.capture = capture

            if not capture.isOpened():
                self.set_status("Connect failed - retrying")
                with self.lock:
                    self.latest_snapshot_frame = None
                    self.last_snapshot_at = 0.0
                    self.latest_detections = []
                try:
                    capture.release()
                except Exception:
                    pass
                self.capture = None
                self.stop_event.wait(reconnect_delay_seconds)
                continue

            self.set_status("Live")
            while not self.stop_event.is_set():
                ok, frame = capture.read()
                if not ok or frame is None:
                    self.set_status("Signal lost - retrying")
                    with self.lock:
                        self.latest_snapshot_frame = None
                        self.last_snapshot_at = 0.0
                        self.latest_detections = []
                    break

                with self.lock:
                    self.latest_frame = frame.copy()
                    self.last_frame_at = time.time()
                    self.last_shape = frame.shape[:2]
                    self.frame_index += 1
                    self.status = "Live"

            try:
                capture.release()
            except Exception:
                pass
            self.capture = None

            if not self.stop_event.is_set():
                self.stop_event.wait(reconnect_delay_seconds)

    def capture_snapshot_frame(self):
        capture = self.create_video_capture(self.camera_spec["rtsp_url"])
        self.capture = capture
        try:
            if not capture.isOpened():
                return None

            ok, frame = capture.read()
            if not ok or frame is None:
                return None
            return frame
        finally:
            try:
                capture.release()
            except Exception:
                pass
            if self.capture is capture:
                self.capture = None

    def get_snapshot(self):
        with self.lock:
            live_frame = None if self.latest_frame is None else self.latest_frame.copy()
            snapshot_frame = None if self.latest_snapshot_frame is None else self.latest_snapshot_frame.copy()
            detections = [dict(item) for item in self.latest_detections]
            return (
                live_frame,
                snapshot_frame,
                self.status,
                self.last_frame_at,
                self.last_snapshot_at,
                self.last_shape,
                detections,
                self.inference_status,
                self.last_inference_at,
            )

    def inference_loop(self):
        last_inferred_frame_index = -1
        live_preview_enabled = bool(self.camera_spec.get("live_preview_enabled"))

        while not self.stop_event.is_set():
            with self.lock:
                if live_preview_enabled:
                    should_run = (
                        self.latest_frame is not None
                        and self.frame_index != last_inferred_frame_index
                        and (time.time() - self.last_inference_at) >= DEFAULT_SNAPSHOT_INTERVAL_SECONDS
                    )
                    snapshot_taken_at = time.time() if should_run else 0.0
                else:
                    should_run = self.latest_frame is not None and self.frame_index != last_inferred_frame_index
                    snapshot_taken_at = self.last_frame_at if should_run else 0.0
                frame = None if not should_run else self.latest_frame.copy()
                frame_index = self.frame_index

            if frame is None:
                self.stop_event.wait(0.05)
                continue

            try:
                detections = self.inference_backend.infer(frame)
                detections = self.apply_roi_mask(detections)
                detections = self.attach_geocoordinates(detections)
                detections = self.filter_detection_confidence(detections)
                saved_image_path = ""
                save_failed = False
                if detections:
                    try:
                        saved_image_path = self.save_detection_capture(frame, detections, snapshot_taken_at or time.time())
                        self.last_logged_detection_save_error = ""
                    except Exception as exc:
                        save_failed = True
                        signature = f"{exc.__class__.__name__}: {exc}"
                        if signature != self.last_logged_detection_save_error:
                            write_error_log(
                                "Detection Save Error",
                                "A high-confidence detection was found, but the image could not be archived.",
                                exc=exc,
                                context=(
                                    f"Camera: {self.camera_spec.get('display_name', 'Unknown')}\n"
                                    f"Detections directory: {DETECTIONS_DIR}"
                                ),
                                prefix="detection_save_error",
                            )
                            self.last_logged_detection_save_error = signature
                with self.lock:
                    self.latest_snapshot_frame = frame
                    self.last_snapshot_at = snapshot_taken_at
                    self.latest_detections = detections
                    self.last_inference_at = snapshot_taken_at
                    if save_failed:
                        self.inference_status = f"Photo: {len(detections)} detection(s) | save failed"
                    elif saved_image_path:
                        self.inference_status = f"Photo: {len(detections)} detection(s) | archived"
                    else:
                        self.inference_status = f"Photo: {len(detections)} detection(s)"
                    self.last_logged_inference_error = ""
                last_inferred_frame_index = frame_index
            except Exception as exc:
                with self.lock:
                    self.last_inference_at = snapshot_taken_at or time.time()
                    self.inference_status = f"Inference error: {exc.__class__.__name__}"
                signature = f"{exc.__class__.__name__}: {exc}"
                if signature != self.last_logged_inference_error:
                    write_error_log(
                        "Background Inference Error",
                        "The runtime inference loop failed for one camera.",
                        exc=exc,
                        context=(
                            f"Camera: {self.camera_spec.get('display_name', 'Unknown')}\n"
                            f"RTSP URL: {self.camera_spec.get('rtsp_url', '')}"
                        ),
                        prefix="inference_error",
                    )
                    self.last_logged_inference_error = signature
                last_inferred_frame_index = frame_index
                self.stop_event.wait(0.25)

    @staticmethod
    def filter_detection_confidence(detections, minimum_score=DEFAULT_CONFIDENCE_THRESHOLD):
        kept = []
        for detection in detections:
            try:
                score = float(detection.get("score", 0.0))
            except (TypeError, ValueError):
                score = 0.0
            if score < float(minimum_score):
                continue
            kept.append(dict(detection))

        kept.sort(key=lambda detection: float(detection.get("score", 0.0)), reverse=True)
        return kept

    def apply_roi_mask(self, detections):
        homography_data = self.camera_spec.get("homography_data") or {}
        roi_mask = homography_data.get("roi_mask", {})
        polygon = self.build_roi_polygon(roi_mask)
        if polygon is None:
            return detections

        filtered = []
        for detection in detections:
            x1, y1, x2, y2 = detection["bbox"]
            anchor_x = 0.5 * (x1 + x2)
            anchor_y = float(y2)
            if cv2.pointPolygonTest(polygon, (anchor_x, anchor_y), False) < 0:
                continue

            updated = dict(detection)
            updated["roi_anchor_pixel"] = {"x": int(anchor_x), "y": int(anchor_y)}
            filtered.append(updated)
        return filtered

    @staticmethod
    def build_roi_polygon(roi_mask):
        if not isinstance(roi_mask, dict) or not roi_mask.get("ready"):
            return None

        points = []
        for point in roi_mask.get("points", []):
            if isinstance(point, dict):
                x_value = point.get("x")
                y_value = point.get("y")
            elif isinstance(point, (list, tuple)) and len(point) >= 2:
                x_value, y_value = point[0], point[1]
            else:
                continue

            try:
                points.append([float(x_value), float(y_value)])
            except (TypeError, ValueError):
                continue

        if len(points) < 3:
            return None
        return np.array(points, dtype=np.float32)

    def attach_geocoordinates(self, detections):
        homography_data = self.camera_spec.get("homography_data")
        if not homography_data:
            return detections

        homography = homography_data.get("homography", {})
        matrix = np.array(homography.get("matrix_pixel_to_local_meters", []), dtype=np.float64)
        origin = homography.get("origin_gps", {})
        latitude = origin.get("latitude")
        longitude = origin.get("longitude")
        if matrix.shape != (3, 3) or latitude is None or longitude is None:
            return detections

        cos_lat = math.cos(math.radians(float(latitude)))
        if abs(cos_lat) < 1e-9:
            return detections

        enriched = []
        for detection in detections:
            x1, y1, x2, y2 = detection["bbox"]
            anchor_x = 0.5 * (x1 + x2)
            anchor_y = float(y2)
            homogeneous = matrix @ np.array([anchor_x, anchor_y, 1.0], dtype=np.float64)
            if abs(homogeneous[2]) < 1e-9:
                enriched.append(detection)
                continue

            east_m = homogeneous[0] / homogeneous[2]
            north_m = homogeneous[1] / homogeneous[2]
            projected_lat = float(latitude) + math.degrees(north_m / EARTH_RADIUS_METERS)
            projected_lon = float(longitude) + math.degrees(east_m / (EARTH_RADIUS_METERS * cos_lat))

            updated = dict(detection)
            updated["geo"] = {"latitude": projected_lat, "longitude": projected_lon}
            updated["anchor_pixel"] = {"x": int(anchor_x), "y": int(anchor_y)}
            enriched.append(updated)

        return enriched

    def draw_roi_overlay(self, frame):
        homography_data = self.camera_spec.get("homography_data") or {}
        roi_mask = homography_data.get("roi_mask", {})
        polygon = self.build_roi_polygon(roi_mask)
        annotated = frame.copy()
        if polygon is None:
            return annotated

        polygon_int = np.array(np.round(polygon), dtype=np.int32).reshape((-1, 1, 2))
        overlay = annotated.copy()
        cv2.fillPoly(overlay, [polygon_int], COLOR_READY_FILL)
        cv2.addWeighted(overlay, 0.14, annotated, 0.86, 0, annotated)
        cv2.polylines(annotated, [polygon_int], True, COLOR_READY, 2, cv2.LINE_AA)
        for point in polygon_int.reshape(-1, 2):
            cv2.circle(annotated, tuple(point), 4, COLOR_READY, -1, cv2.LINE_AA)
        return annotated

    @staticmethod
    def draw_detection_label(image, x, y, color, title, coordinates_text=None):
        font = cv2.FONT_HERSHEY_SIMPLEX
        lines = [(title[:56], 0.58, 2)]
        if coordinates_text:
            lines.append((coordinates_text[:60], 0.62, 2))

        box_width = 0
        box_height = 12
        measured = []
        for text, scale, thickness in lines:
            (text_width, text_height), baseline = cv2.getTextSize(text, font, scale, thickness)
            measured.append((text, scale, thickness, text_width, text_height, baseline))
            box_width = max(box_width, text_width)
            box_height += text_height + baseline + 8

        box_x1 = max(0, x)
        box_y2 = max(28, y - 8)
        box_y1 = box_y2 - box_height
        if box_y1 < 0:
            box_y1 = min(max(0, y + 8), max(0, image.shape[0] - box_height))
            box_y2 = min(image.shape[0] - 1, box_y1 + box_height)
        box_x2 = min(image.shape[1] - 1, box_x1 + box_width + 18)

        overlay = image.copy()
        cv2.rectangle(overlay, (box_x1, box_y1), (box_x2, box_y2), COLOR_SURFACE, -1, cv2.LINE_AA)
        cv2.addWeighted(overlay, 0.74, image, 0.26, 0, image)
        cv2.rectangle(image, (box_x1, box_y1), (box_x2, box_y2), color, 1, cv2.LINE_AA)

        cursor_y = box_y1 + 18
        for text, scale, thickness, _, text_height, baseline in measured:
            cv2.putText(image, text, (box_x1 + 8, cursor_y), font, scale, color, thickness, cv2.LINE_AA)
            cursor_y += text_height + baseline + 6

    def annotate_detection_capture(self, frame, detections, captured_at):
        annotated = self.draw_roi_overlay(frame)
        capture_text = datetime.fromtimestamp(float(captured_at or time.time())).strftime("%Y-%m-%d %H:%M:%S")
        header = f"{self.camera_spec.get('display_name', 'Camera')} | {capture_text}"
        (header_w, header_h), baseline = cv2.getTextSize(header, cv2.FONT_HERSHEY_SIMPLEX, 0.56, 2)
        overlay = annotated.copy()
        cv2.rectangle(overlay, (12, 12), (28 + header_w, 24 + header_h + baseline), COLOR_SURFACE_ALT, -1, cv2.LINE_AA)
        cv2.addWeighted(overlay, 0.82, annotated, 0.18, 0, annotated)
        cv2.putText(annotated, header, (20, 20 + header_h), cv2.FONT_HERSHEY_SIMPLEX, 0.56, COLOR_TEXT, 2, cv2.LINE_AA)

        for detection in detections:
            x1, y1, x2, y2 = detection["bbox"]
            color = color_for_detection_class(detection["class_id"])
            cv2.rectangle(annotated, (x1, y1), (x2, y2), color, 2, cv2.LINE_AA)
            coordinates_text = format_detection_coordinates(detection)
            label = f"{detection['label']} {float(detection['score']):.2f}"
            self.draw_detection_label(annotated, x1, y1, color, label, coordinates_text=coordinates_text)

            anchor = detection.get("anchor_pixel") or detection.get("roi_anchor_pixel")
            if isinstance(anchor, dict) and anchor.get("x") is not None and anchor.get("y") is not None:
                anchor_x = int(round(float(anchor["x"])))
                anchor_y = int(round(float(anchor["y"])))
                cv2.circle(annotated, (anchor_x, anchor_y), 4, color, -1, cv2.LINE_AA)

        return annotated

    def save_detection_capture(self, frame, detections, captured_at):
        saved_at = float(captured_at or time.time())
        image_path, metadata_path = build_detection_artifact_paths(
            self.camera_spec.get("display_name", "camera"),
            timestamp=saved_at,
            extension=DETECTION_IMAGE_EXTENSION,
        )

        annotated = self.annotate_detection_capture(frame, detections, saved_at)
        save_ok = cv2.imwrite(image_path, annotated, [int(cv2.IMWRITE_JPEG_QUALITY), 95])
        if not save_ok:
            raise IOError(f"OpenCV could not save the detection image to {image_path}")

        metadata = {
            "saved_at": datetime.fromtimestamp(saved_at).strftime("%Y-%m-%d %H:%M:%S"),
            "confidence_threshold": DEFAULT_CONFIDENCE_THRESHOLD,
            "image_path": image_path,
            "camera": {
                "id": self.camera_spec.get("id", ""),
                "display_name": self.camera_spec.get("display_name", ""),
                "rtsp_url": self.camera_spec.get("rtsp_url", ""),
            },
            "detections": [],
        }

        for detection in detections:
            entry = {
                "label": detection.get("label", ""),
                "score": float(detection.get("score", 0.0)),
                "class_id": int(detection.get("class_id", -1)),
                "bbox": [int(value) for value in detection.get("bbox", ())],
                "coordinates_text": format_detection_coordinates(detection),
            }
            if isinstance(detection.get("geo"), dict):
                entry["geo"] = {
                    "latitude": float(detection["geo"]["latitude"]),
                    "longitude": float(detection["geo"]["longitude"]),
                }
            if isinstance(detection.get("anchor_pixel"), dict):
                entry["anchor_pixel"] = {
                    "x": int(round(float(detection["anchor_pixel"]["x"]))),
                    "y": int(round(float(detection["anchor_pixel"]["y"]))),
                }
            if isinstance(detection.get("roi_anchor_pixel"), dict):
                entry["roi_anchor_pixel"] = {
                    "x": int(round(float(detection["roi_anchor_pixel"]["x"]))),
                    "y": int(round(float(detection["roi_anchor_pixel"]["y"]))),
                }
            metadata["detections"].append(entry)

        with open(metadata_path, "w", encoding="utf-8") as file:
            json.dump(metadata, file, indent=2)

        return image_path

    def stop(self):
        self.stop_event.set()
        try:
            if self.capture is not None:
                self.capture.release()
        except Exception:
            pass
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=2.0)
        if self.inference_thread and self.inference_thread.is_alive():
            self.inference_thread.join(timeout=2.0)


class MultiCameraRuntime(IntegratedConfigurator):
    def get_work_area(self):
        try:
            return super().get_work_area()
        except AttributeError:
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
        try:
            return super().fit_window_to_work_area(window, width, height, margin=margin)
        except AttributeError:
            window.update_idletasks()
            work_x, work_y, work_w, work_h = self.get_work_area()
            fitted_width = min(int(width), max(320, int(work_w) - margin * 2))
            fitted_height = min(int(height), max(240, int(work_h) - margin * 2))
            pos_x = work_x + max(0, (work_w - fitted_width) // 2)
            pos_y = work_y + max(0, (work_h - fitted_height) // 4)
            window.geometry(f"{fitted_width}x{fitted_height}+{pos_x}+{pos_y}")
            return fitted_width, fitted_height

    def __init__(self):
        self.root = tk.Tk()
        self.root.title("Wavetech Multi-Camera Runtime")
        self.root.configure(bg=TK_BG)
        self.root.protocol("WM_DELETE_WINDOW", self.handle_close)

        self.cameras = []
        self.camera_counter = 1
        self.model = None
        self.model_info = None
        self.inference_backend = None
        self.inference_backend_path = ""
        self.runtime_window_name = "Wavetech Multi-Camera Runtime"

        self.model_path_var = tk.StringVar(value="")
        self.model_status_var = tk.StringVar(value="No .pt model loaded yet.")
        self.home_status_var = tk.StringVar(value="Use the homography configurator, add cameras, assign JSON files, then launch the runtime.")

        self.configure_tk_theme()
        fitted_width, fitted_height = self.fit_window_to_work_area(self.root, 1180, 820, margin=16)
        self.root.minsize(min(fitted_width, 980), min(fitted_height, 720))
        self.build_home_screen()

    def run_activity_task(self, parent, title, status_text, worker, timeout_seconds):
        activity = self.create_activity_dialog(title, status_text, parent)
        message_queue = queue.Queue()
        result = {"value": None, "error": None}
        started_at = time.time()
        finished = False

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

        while not finished:
            if not activity["window"].winfo_exists():
                result["error"] = TimeoutError(f"{title} window was closed before the task finished.")
                break

            try:
                while True:
                    kind, *payload = message_queue.get_nowait()
                    if kind == "log":
                        message, status = payload
                        self.append_activity_log(activity, message, status)
                    elif kind == "result":
                        result["value"] = payload[0]
                        finished = True
                    elif kind == "error":
                        result["error"] = payload[0]
                        finished = True
            except queue.Empty:
                pass

            if finished:
                break

            if timeout_seconds is not None and (time.time() - started_at) > timeout_seconds:
                self.append_activity_log(activity, f"{title} timed out after {timeout_seconds} seconds.", "Timed out.")
                result["error"] = TimeoutError(f"{title} timed out after {timeout_seconds} seconds.")
                break

            try:
                parent.update()
            except tk.TclError:
                result["error"] = RuntimeError(f"{title} was interrupted because the UI was closed.")
                break
            time.sleep(0.05)

        if result["error"] is not None:
            activity["progress"].stop()
            activity["close_button"].config(state="normal")
            activity["window"].protocol("WM_DELETE_WINDOW", lambda: activity["close_var"].set(True))
            self.append_activity_log(activity, "Review the logs above, then close this window when you are done.", "Task failed.")
            while not activity["close_var"].get():
                try:
                    parent.update()
                except tk.TclError:
                    break
                time.sleep(0.05)
            self.close_activity_dialog(activity)
            raise result["error"]

        self.close_activity_dialog(activity)
        return result["value"]

    def build_home_screen(self):
        outer = ttk.Frame(self.root, style="App.TFrame")
        outer.pack(fill="both", expand=True)

        viewport = tk.Canvas(
            outer,
            bg=TK_BG,
            bd=0,
            highlightthickness=0,
            relief="flat",
        )
        viewport.pack(side="left", fill="both", expand=True)

        page_scrollbar = ttk.Scrollbar(outer, orient="vertical", command=viewport.yview)
        page_scrollbar.pack(side="right", fill="y")
        viewport.configure(yscrollcommand=page_scrollbar.set)

        content = ttk.Frame(viewport, style="App.TFrame", padding=20)
        content_window = viewport.create_window((0, 0), window=content, anchor="nw")

        def update_scroll_region(_event=None):
            viewport.configure(scrollregion=viewport.bbox("all"))

        def fit_content_width(event):
            viewport.itemconfigure(content_window, width=event.width)

        content.bind("<Configure>", update_scroll_region)
        viewport.bind("<Configure>", fit_content_width)

        card = ttk.Frame(content, style="Card.TFrame", padding=24)
        card.pack(fill="both", expand=True)

        ttk.Label(card, text="Wavetech Multi-Camera Runtime", style="Title.TLabel").pack(anchor="w")
        ttk.Label(
            card,
            text="Load a `.pt` model, add one or more cameras by LAN discovery or RTSP, assign a homography JSON to each camera, and run a multi-camera dashboard.",
            style="Body.TLabel",
            wraplength=980,
            justify="left",
        ).pack(anchor="w", pady=(6, 18))

        model_card = ttk.Frame(card, style="Card.TFrame", padding=18)
        model_card.pack(fill="x")
        ttk.Label(model_card, text="Model Loader", style="DialogTitle.TLabel").pack(anchor="w")
        ttk.Label(
            model_card,
            text="Select the `.pt` model file you want ready at runtime. Choosing a file now validates it immediately and registers it on the home screen, while the actual Ultralytics/PyTorch backend loads only when you start the runtime.",
            style="Body.TLabel",
            wraplength=980,
            justify="left",
        ).pack(anchor="w", pady=(6, 14))

        model_field = tk.Entry(
            model_card,
            textvariable=self.model_path_var,
            bg=TK_FIELD,
            fg=TK_TEXT,
            insertbackground=TK_TEXT,
            relief="flat",
            bd=0,
            highlightthickness=1,
            highlightbackground=TK_BORDER,
            highlightcolor="#14B8A6",
            font=self.font_body,
        )
        model_field.pack(fill="x", ipady=9)

        model_actions = ttk.Frame(model_card, style="Card.TFrame")
        model_actions.pack(fill="x", pady=(12, 0))
        ttk.Button(model_actions, text="Upload PT", style="Primary.TButton", command=self.browse_model_file).pack(side="right")
        ttk.Button(model_actions, text="Clear Model", style="Secondary.TButton", command=self.clear_loaded_model).pack(side="right", padx=(0, 10))
        ttk.Label(model_card, textvariable=self.model_status_var, style="Hint.TLabel", wraplength=980, justify="left").pack(anchor="w", pady=(12, 0))

        cameras_card = ttk.Frame(card, style="Card.TFrame", padding=18)
        cameras_card.pack(fill="both", expand=True, pady=(18, 0))

        header_row = ttk.Frame(cameras_card, style="Card.TFrame")
        header_row.pack(fill="x")
        ttk.Label(header_row, text="Camera Runtime List", style="DialogTitle.TLabel").pack(side="left", anchor="w")

        ttk.Label(
            cameras_card,
            text="Each camera row can come from LAN discovery or direct RTSP. Load a matching homography JSON for each stream if you want it ready for projection-aware runtime use.",
            style="Body.TLabel",
            wraplength=980,
            justify="left",
        ).pack(anchor="w", pady=(6, 12))

        action_bar_outer = ttk.Frame(cameras_card, style="Card.TFrame")
        action_bar_outer.pack(fill="x", pady=(0, 12))

        action_bar_canvas = tk.Canvas(
            action_bar_outer,
            bg=TK_CARD,
            bd=0,
            highlightthickness=0,
            relief="flat",
            height=58,
        )
        action_bar_canvas.pack(fill="x", expand=True)

        action_bar_scrollbar = ttk.Scrollbar(action_bar_outer, orient="horizontal", command=action_bar_canvas.xview)
        action_bar_scrollbar.pack(fill="x", pady=(6, 0))
        action_bar_canvas.configure(xscrollcommand=action_bar_scrollbar.set)

        action_bar = ttk.Frame(action_bar_canvas, style="Card.TFrame")
        action_bar_window = action_bar_canvas.create_window((0, 0), window=action_bar, anchor="nw")

        def update_action_bar_scroll(_event=None):
            action_bar_canvas.configure(scrollregion=action_bar_canvas.bbox("all"))

        def keep_action_bar_height(event):
            action_bar_canvas.itemconfigure(action_bar_window, height=event.height)

        action_bar.bind("<Configure>", update_action_bar_scroll)
        action_bar_canvas.bind("<Configure>", keep_action_bar_height)

        ttk.Button(action_bar, text="Homography Configurator", style="Secondary.TButton", command=self.open_configurator).pack(side="left")
        ttk.Button(action_bar, text="Add Camera", style="Primary.TButton", command=self.add_camera).pack(side="left")
        ttk.Button(
            action_bar,
            text="Load Homography",
            style="Secondary.TButton",
            command=self.load_homography_for_selected_camera,
        ).pack(side="left", padx=(10, 0))
        ttk.Button(action_bar, text="Remove Camera", style="Secondary.TButton", command=self.remove_selected_camera).pack(side="left", padx=(10, 0))
        ttk.Button(action_bar, text="Load Camera Settings", style="Secondary.TButton", command=self.load_camera_settings).pack(side="left", padx=(10, 0))
        ttk.Button(action_bar, text="Save Camera Settings", style="Secondary.TButton", command=self.save_camera_settings).pack(side="left", padx=(10, 0))
        ttk.Button(action_bar, text="Run Cameras", style="Primary.TButton", command=self.run_dashboard).pack(side="left", padx=(10, 0))

        table_container = ttk.Frame(cameras_card, style="Card.TFrame")
        table_container.pack(fill="both", expand=True)

        columns = ("camera", "method", "endpoint", "homography", "status")
        self.camera_tree = ttk.Treeview(table_container, columns=columns, show="headings", height=10)
        self.camera_tree.heading("camera", text="Camera")
        self.camera_tree.heading("method", text="Method")
        self.camera_tree.heading("endpoint", text="Endpoint")
        self.camera_tree.heading("homography", text="Homography")
        self.camera_tree.heading("status", text="Ready State")
        self.camera_tree.column("camera", width=190, anchor="w")
        self.camera_tree.column("method", width=130, anchor="center")
        self.camera_tree.column("endpoint", width=300, anchor="w")
        self.camera_tree.column("homography", width=240, anchor="w")
        self.camera_tree.column("status", width=210, anchor="center")
        self.camera_tree.pack(side="left", fill="both", expand=True)

        scrollbar = ttk.Scrollbar(table_container, orient="vertical", command=self.camera_tree.yview)
        scrollbar.pack(side="right", fill="y")
        self.camera_tree.configure(yscrollcommand=scrollbar.set)

        footer = ttk.Frame(card, style="Card.TFrame")
        footer.pack(fill="x", pady=(18, 0))
        ttk.Label(footer, textvariable=self.home_status_var, style="Hint.TLabel", wraplength=980, justify="left").pack(anchor="w")

    def browse_model_file(self):
        selected = filedialog.askopenfilename(
            parent=self.root,
            title="Select PT Model",
            filetypes=[("PyTorch PT Model", "*.pt"), ("All Files", "*.*")],
        )
        if not selected:
            return

        self.model_path_var.set(selected)
        if self.inference_backend_path != selected:
            self.inference_backend = None
            self.inference_backend_path = ""
        self.model_status_var.set(f"Validating {os.path.basename(selected)}...")
        self.load_selected_model()

    def list_available_logs(self, limit=ERROR_LOG_DIALOG_LIMIT):
        return list_log_files(limit=limit)

    def show_logged_error(self, title, summary, exc=None, parent=None, context=None):
        log_path = write_error_log(title, summary, exc=exc, context=context)
        message_parts = [summary]
        if exc is not None:
            message_parts.append(f"{exc.__class__.__name__}: {exc}")
        message_parts.append(f"Saved error log:\n{log_path}")
        message_parts.append(format_log_listing(limit=ERROR_LOG_DIALOG_LIMIT))
        messagebox.showerror(title, "\n\n".join(message_parts), parent=parent or self.root)

    def load_selected_model(self):
        model_path = self.model_path_var.get().strip()
        if not model_path:
            messagebox.showerror("No Model Selected", "Choose a `.pt` model file first.", parent=self.root)
            return

        try:
            result = self.run_activity_task(
                self.root,
                "Model Load",
                "Validating PT model file...",
                lambda logger: self.load_pt_model(model_path, logger),
                timeout_seconds=20,
            )
        except Exception as exc:
            self.model = None
            self.model_info = None
            self.model_status_var.set("Model load failed.")
            self.show_logged_error(
                "Model Load Failed",
                "Could not validate the selected PT model file.",
                exc=exc,
                parent=self.root,
                context=f"Model path: {model_path}",
            )
            return

        self.model = result["model"]
        self.model_info = result
        self.inference_backend = None
        self.inference_backend_path = ""
        size_mb = result.get("file_size_mb", 0.0)
        self.model_status_var.set(f"Registered {os.path.basename(model_path)} | {size_mb:.2f} MB")
        self.home_status_var.set(
            "Model file registered successfully. Actual inference at runtime still requires Ultralytics / PyTorch in this Python environment."
        )

    def load_pt_model(self, model_path, logger):
        logger(f"Selected model file: {model_path}")
        if not os.path.exists(model_path):
            raise FileNotFoundError("The selected model file does not exist.")

        if os.path.splitext(model_path)[1].lower() != ".pt":
            raise ValueError("The selected file does not have a `.pt` extension.")

        file_size_bytes = os.path.getsize(model_path)
        file_size_mb = file_size_bytes / (1024 * 1024)
        logger(f"File size: {file_size_mb:.2f} MB")
        logger("PT file path verified.", "Inspecting PT model path...")
        logger("Model file registered for runtime.", "Model ready.")
        return {
            "model": {"path": model_path, "mode": "deferred_pt"},
            "path": model_path,
            "file_size_mb": file_size_mb,
        }

    def clear_loaded_model(self):
        self.model = None
        self.model_info = None
        self.inference_backend = None
        self.inference_backend_path = ""
        self.model_path_var.set("")
        self.model_status_var.set("No .pt model loaded yet.")
        self.home_status_var.set("Model selection cleared.")

    def open_configurator(self):
        self.root.withdraw()
        try:
            try:
                configurator = IntegratedConfigurator(root=self.root)
            except TypeError as exc:
                if "root" not in str(exc):
                    raise
                configurator = IntegratedConfigurator()

            if getattr(configurator, "cancelled", False):
                self.home_status_var.set("Homography configurator cancelled.")
                return

            configurator.run()
            config_path = getattr(configurator, "config_file_path", "")
            if config_path:
                self.home_status_var.set(f"Configurator closed. Latest saved target: {os.path.basename(config_path)}")
            else:
                self.home_status_var.set("Configurator closed.")
        except Exception as exc:
            self.root.deiconify()
            self.root.lift()
            self.show_logged_error(
                "Configurator Failed",
                "The homography configurator could not be launched from the combined runtime app.",
                exc=exc,
                parent=self.root,
            )
        finally:
            try:
                cv2.destroyAllWindows()
            except cv2.error:
                pass
            self.root.deiconify()
            self.root.lift()

    def validate_homography_payload(self, data):
        if not isinstance(data, dict):
            raise ValueError("Homography data must be a JSON object.")

        homography = data.get("homography")
        if not isinstance(homography, dict):
            raise ValueError("Missing `homography` section.")
        if not homography.get("ready"):
            raise ValueError("This homography config is not marked ready yet.")
        if not self.is_valid_3x3_matrix(homography.get("matrix_pixel_to_local_meters")):
            raise ValueError("Missing a valid `matrix_pixel_to_local_meters` value.")
        if not self.is_valid_3x3_matrix(homography.get("matrix_local_meters_to_pixel")):
            raise ValueError("Missing a valid `matrix_local_meters_to_pixel` value.")
        origin = homography.get("origin_gps", {})
        if "latitude" not in origin or "longitude" not in origin:
            raise ValueError("Missing `origin_gps.latitude` or `origin_gps.longitude`.")
        return data

    def resolve_saved_homography(self, homography_path, homography_data):
        if isinstance(homography_data, dict):
            try:
                return self.validate_homography_payload(homography_data)
            except Exception:
                pass

        if homography_path and os.path.exists(homography_path):
            try:
                return self.load_homography_config(homography_path)
            except Exception:
                return None
        return None

    def append_runtime_camera_entry(self, connection):
        rtsp_url = str(connection.get("rtsp_url") or "").strip()
        if not rtsp_url:
            raise ValueError("Camera entry is missing an RTSP URL.")

        camera_id = f"CAM{self.camera_counter}"
        self.camera_counter += 1

        meta = dict(connection.get("meta") or {})
        display_name = str(connection.get("display_name") or meta.get("display_name") or f"Camera {camera_id}")
        meta["display_name"] = display_name

        homography_path = str(connection.get("homography_path") or "").strip()
        homography_data = self.resolve_saved_homography(homography_path, connection.get("homography_data"))

        camera = {
            "id": camera_id,
            "display_name": display_name,
            "rtsp_url": rtsp_url,
            "method": str(connection.get("method") or "manual_rtsp"),
            "meta": meta,
            "resolution": dict(connection.get("resolution") or {}),
            "homography_path": homography_path,
            "homography_data": homography_data,
            "live_preview_enabled": bool(connection.get("live_preview_enabled", False)),
        }
        self.cameras.append(camera)
        return camera

    def set_loaded_model_path(self, model_path):
        normalized_path = str(model_path or "").strip()
        current_path = self.model_path_var.get().strip()
        if normalized_path != current_path:
            self.model = None
            self.model_info = None
            self.inference_backend = None
            self.inference_backend_path = ""

        self.model_path_var.set(normalized_path)
        if not normalized_path:
            self.model_status_var.set("No .pt model loaded yet.")
            return

        model_name = os.path.basename(normalized_path)
        if os.path.exists(normalized_path):
            self.model_status_var.set(f"Loaded saved model path: {model_name}. It will be used at runtime.")
        else:
            self.model_status_var.set(f"Loaded saved model path: {model_name}. File not found yet on this machine.")

    def load_camera_settings(self):
        selected = filedialog.askopenfilename(
            parent=self.root,
            title="Load Runtime Camera Settings",
            filetypes=[("JSON Files", "*.json"), ("All Files", "*.*")],
        )
        if not selected:
            return

        try:
            with open(selected, "r", encoding="utf-8") as file:
                payload = json.load(file)
        except Exception as exc:
            self.show_logged_error(
                "Load Failed",
                "Could not read the selected runtime camera settings file.",
                exc=exc,
                parent=self.root,
                context=f"Settings path: {selected}",
            )
            return

        if not isinstance(payload, dict):
            messagebox.showerror(
                "Invalid Settings File",
                "The selected JSON must contain a top-level object with a `cameras` list.",
                parent=self.root,
            )
            return

        cameras_data = payload.get("cameras")
        if not isinstance(cameras_data, list):
            messagebox.showerror(
                "Invalid Settings File",
                "The selected JSON does not contain a `cameras` list.",
                parent=self.root,
            )
            return

        replace_existing = True
        if self.cameras:
            choice = messagebox.askyesnocancel(
                "Load Camera Settings",
                "Replace the current runtime cameras with the loaded file?\n\nYes = replace current cameras\nNo = append loaded cameras\nCancel = keep everything unchanged",
                parent=self.root,
            )
            if choice is None:
                return
            replace_existing = bool(choice)

        prepared_connections = []
        warnings = []
        for index, saved_camera in enumerate(cameras_data, start=1):
            if not isinstance(saved_camera, dict):
                warnings.append(f"Camera #{index}: skipped because the entry is not a JSON object.")
                continue

            rtsp_url = str(saved_camera.get("rtsp_url") or "").strip()
            if not rtsp_url:
                warnings.append(f"Camera #{index}: skipped because the RTSP URL is missing.")
                continue

            meta = dict(saved_camera.get("meta") or {})
            display_name = str(saved_camera.get("display_name") or meta.get("display_name") or f"Imported Camera {index}")
            homography_path = str(saved_camera.get("homography_path") or "").strip()
            homography_data = self.resolve_saved_homography(homography_path, saved_camera.get("homography_data"))
            if homography_path and homography_data is None:
                warnings.append(f"{display_name}: homography was not restored and will need to be loaded again.")

            prepared_connections.append(
                {
                    "display_name": display_name,
                    "rtsp_url": rtsp_url,
                    "method": str(saved_camera.get("method") or "manual_rtsp"),
                    "meta": meta,
                    "resolution": dict(saved_camera.get("resolution") or {}),
                    "homography_path": homography_path,
                    "homography_data": homography_data,
                    "live_preview_enabled": bool(saved_camera.get("live_preview_enabled", False)),
                }
            )

        if not prepared_connections:
            warning_text = "\n".join(warnings[:8]) if warnings else "No valid camera entries were found."
            messagebox.showerror("No Cameras Loaded", warning_text, parent=self.root)
            return

        if replace_existing:
            self.cameras = []

        added_ids = []
        for connection in prepared_connections:
            camera = self.append_runtime_camera_entry(connection)
            added_ids.append(camera["id"])

        loaded_model_path = str(payload.get("model_path") or "").strip()
        if replace_existing or loaded_model_path:
            self.set_loaded_model_path(loaded_model_path)
        self.refresh_camera_tree()
        if added_ids:
            self.camera_tree.selection_set(*added_ids)
            self.camera_tree.focus(added_ids[-1])

        summary = f"Loaded {len(added_ids)} camera setting(s) from {os.path.basename(selected)}."
        if warnings:
            summary += f" {len(warnings)} warning(s) need review."
            messagebox.showwarning(
                "Camera Settings Loaded With Warnings",
                summary + "\n\n" + "\n".join(warnings[:10]),
                parent=self.root,
            )
        self.home_status_var.set(summary)

    def save_camera_settings(self):
        if not self.cameras:
            messagebox.showinfo("No Cameras Added", "Add at least one camera before saving runtime camera settings.", parent=self.root)
            return

        default_name = "runtime_camera_settings.json"
        if len(self.cameras) == 1:
            default_name = f"{sanitize_filename_component(self.cameras[0].get('display_name'), fallback='camera')}_runtime.json"

        selected = filedialog.asksaveasfilename(
            parent=self.root,
            title="Save Runtime Camera Settings",
            defaultextension=".json",
            initialfile=default_name,
            filetypes=[("JSON Files", "*.json"), ("All Files", "*.*")],
        )
        if not selected:
            return

        payload = {
            "saved_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "model_path": self.model_path_var.get().strip(),
            "snapshot_interval_seconds": DEFAULT_SNAPSHOT_INTERVAL_SECONDS,
            "camera_count": len(self.cameras),
            "cameras": [],
        }

        for camera in self.cameras:
            payload["cameras"].append(
                {
                    "id": camera.get("id", ""),
                    "display_name": camera.get("display_name", ""),
                    "rtsp_url": camera.get("rtsp_url", ""),
                    "method": camera.get("method", ""),
                    "meta": dict(camera.get("meta") or {}),
                    "resolution": dict(camera.get("resolution") or {}),
                    "homography_path": camera.get("homography_path", ""),
                    "homography_data": camera.get("homography_data"),
                    "live_preview_enabled": bool(camera.get("live_preview_enabled")),
                    "runtime_mode": "live_preview" if camera.get("live_preview_enabled") else "snapshot_only",
                }
            )

        try:
            with open(selected, "w", encoding="utf-8") as file:
                json.dump(payload, file, indent=2)
        except Exception as exc:
            self.show_logged_error(
                "Save Failed",
                "Could not save the runtime camera settings file.",
                exc=exc,
                parent=self.root,
                context=f"Settings path: {selected}",
            )
            return

        self.home_status_var.set(f"Saved camera settings to {os.path.basename(selected)}.")

    def add_camera(self):
        connection_result = self.show_camera_source_dialog()
        if not connection_result:
            return

        if isinstance(connection_result, dict) and isinstance(connection_result.get("connections"), list):
            connections = connection_result["connections"]
        elif isinstance(connection_result, list):
            connections = connection_result
        else:
            connections = [connection_result]

        try:
            added_ids = []
            added_names = []
            for connection in connections:
                camera = self.append_runtime_camera_entry(connection)
                added_ids.append(camera["id"])
                added_names.append(camera["display_name"])
        except Exception as exc:
            self.show_logged_error(
                "Add Camera Failed",
                "The selected camera settings could not be added to the runtime list.",
                exc=exc,
                parent=self.root,
                context=f"Returned camera data: {connections}",
            )
            return

        self.refresh_camera_tree()
        self.camera_tree.selection_set(*added_ids)
        self.camera_tree.focus(added_ids[-1])
        if len(added_names) == 1:
            self.home_status_var.set(f"Added {added_names[0]}. Load a homography JSON for it when ready.")
        else:
            self.home_status_var.set(f"Added {len(added_names)} cameras with shared runtime settings. Load homography JSON files for them when ready.")

    def remove_selected_camera(self):
        camera = self.get_selected_camera()
        if not camera:
            messagebox.showinfo("No Camera Selected", "Select a camera row first.", parent=self.root)
            return
        self.cameras = [entry for entry in self.cameras if entry["id"] != camera["id"]]
        self.refresh_camera_tree()
        self.home_status_var.set(f"Removed {camera['display_name']} from the runtime list.")

    def load_homography_for_selected_camera(self):
        camera = self.get_selected_camera()
        if not camera:
            messagebox.showinfo("No Camera Selected", "Select a camera row first.", parent=self.root)
            return

        selected = filedialog.askopenfilename(
            parent=self.root,
            title=f"Select Homography JSON for {camera['display_name']}",
            filetypes=[("Homography JSON", "*.json"), ("All Files", "*.*")],
        )
        if not selected:
            return

        try:
            homography_data = self.load_homography_config(selected)
        except Exception as exc:
            self.show_logged_error(
                "Invalid Homography",
                "Could not use the selected homography file.",
                exc=exc,
                parent=self.root,
                context=f"Homography path: {selected}",
            )
            return

        camera["homography_path"] = selected
        camera["homography_data"] = homography_data
        self.refresh_camera_tree()
        self.home_status_var.set(f"Loaded {os.path.basename(selected)} for {camera['display_name']}.")

    def load_homography_config(self, path):
        with open(path, "r", encoding="utf-8") as file:
            data = json.load(file)
        return self.validate_homography_payload(data)

    def is_valid_3x3_matrix(self, matrix):
        if not isinstance(matrix, list) or len(matrix) != 3:
            return False
        for row in matrix:
            if not isinstance(row, list) or len(row) != 3:
                return False
        return True

    def get_selected_camera(self):
        selection = self.camera_tree.selection()
        if not selection:
            return None
        selected_id = selection[0]
        for camera in self.cameras:
            if camera["id"] == selected_id:
                return camera
        return None

    def refresh_camera_tree(self):
        for item_id in self.camera_tree.get_children():
            self.camera_tree.delete(item_id)

        for camera in self.cameras:
            homography_name = os.path.basename(camera["homography_path"]) if camera["homography_path"] else "Not loaded"
            endpoint = camera["meta"].get("camera_ip") or self.sanitize_rtsp_url(camera["rtsp_url"])
            homography_state = "Ready" if camera["homography_data"] else "No homography"
            runtime_mode = "Live view" if camera.get("live_preview_enabled") else "10s photos"
            ready_state = f"{homography_state} | {runtime_mode}"
            method_label = "LAN Discovery" if camera["method"] == "lan_discovery" else "Direct RTSP"
            self.camera_tree.insert(
                "",
                "end",
                iid=camera["id"],
                values=(camera["display_name"], method_label, endpoint, homography_name, ready_state),
            )

    def show_camera_source_dialog(self):
        dialog = tk.Toplevel(self.root)
        dialog.title("Add Runtime Camera")
        dialog.configure(bg=TK_BG)
        dialog.resizable(False, False)
        dialog.transient(self.root)

        result = {}
        discovered_devices = []

        username_var = tk.StringVar(value="admin")
        password_var = tk.StringVar(value="")
        rtsp_port_var = tk.StringVar(value="554")
        manual_rtsp_var = tk.StringVar(value=DEFAULT_RTSP)
        live_preview_var = tk.BooleanVar(value=False)
        status_var = tk.StringVar(value="Choose LAN discovery or direct RTSP, then validate the stream before adding it.")

        outer = self.create_scrollable_container(dialog, padding=18)

        card = ttk.Frame(outer, style="Card.TFrame", padding=22)
        card.pack(fill="both", expand=True)

        ttk.Label(card, text="Add Runtime Camera", style="Title.TLabel").pack(anchor="w")
        ttk.Label(
            card,
            text="This runtime launcher supports the same camera connection methods as the configurator. Use LAN discovery for local cameras or connect directly with RTSP.",
            style="Body.TLabel",
            wraplength=760,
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
            text="Scan the local network, select one or more discovered devices, and validate them with the same credentials before adding them to the runtime list.",
            style="Body.TLabel",
            wraplength=760,
            justify="left",
        ).pack(anchor="w", pady=(8, 4))
        ttk.Label(
            discovery_frame,
            text="Tip: use Ctrl or Shift to select multiple cameras in the list.",
            style="Hint.TLabel",
            wraplength=760,
            justify="left",
        ).pack(anchor="w", pady=(0, 12))

        tree_container = ttk.Frame(discovery_frame, style="Card.TFrame")
        tree_container.pack(fill="both", expand=True)

        columns = ("name", "ip", "ports", "source")
        tree = ttk.Treeview(tree_container, columns=columns, show="headings", height=10, selectmode="extended")
        tree.heading("name", text="Camera")
        tree.heading("ip", text="IP Address")
        tree.heading("ports", text="Open Ports")
        tree.heading("source", text="Detection")
        tree.column("name", width=250, anchor="w")
        tree.column("ip", width=140, anchor="center")
        tree.column("ports", width=140, anchor="center")
        tree.column("source", width=170, anchor="center")
        tree.pack(side="left", fill="both", expand=True)

        scrollbar = ttk.Scrollbar(tree_container, orient="vertical", command=tree.yview)
        scrollbar.pack(side="right", fill="y")
        tree.configure(yscrollcommand=scrollbar.set)

        credentials = ttk.Frame(discovery_frame, style="Card.TFrame")
        credentials.pack(fill="x", pady=(14, 0))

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
        ttk.Button(discovery_actions, text="Add Selected Cameras", width=22, style="Primary.TButton", command=lambda: connect_selected()).pack(side="right")

        manual_frame = ttk.Frame(notebook, style="Card.TFrame", padding=18)
        notebook.add(manual_frame, text="RTSP")
        ttk.Label(manual_frame, text="Direct RTSP Connection", style="DialogTitle.TLabel").pack(anchor="w")
        ttk.Label(
            manual_frame,
            text="Paste the RTSP stream URL here, validate it, and then add it as a runtime source.",
            style="Body.TLabel",
            wraplength=760,
            justify="left",
        ).pack(anchor="w", pady=(6, 12))

        self.build_labeled_entry(manual_frame, "RTSP URL", manual_rtsp_var)
        ttk.Label(
            manual_frame,
            text="Example: rtsp://admin:YOUR_PASSWORD@192.168.0.234:554/Preview_01_main",
            style="Hint.TLabel",
            wraplength=760,
            justify="left",
        ).pack(anchor="w", pady=(2, 8))

        manual_actions = ttk.Frame(manual_frame, style="Card.TFrame", padding=(0, 4, 0, 6))
        manual_actions.pack(fill="x", pady=(10, 0))
        ttk.Button(manual_actions, text="Connect RTSP", width=18, style="Primary.TButton", command=lambda: connect_manual_rtsp()).pack(side="right")

        runtime_mode_card = ttk.Frame(card, style="Card.TFrame", padding=14)
        runtime_mode_card.pack(fill="x", pady=(16, 0))
        ttk.Label(runtime_mode_card, text="Runtime Capture Mode", style="DialogTitle.TLabel").pack(anchor="w")
        ttk.Label(
            runtime_mode_card,
            text="Leave live preview off to wake the camera every 10 seconds, capture one photo, run AI on that photo, then disconnect again.",
            style="Body.TLabel",
            wraplength=760,
            justify="left",
        ).pack(anchor="w", pady=(6, 10))
        preview_checkbox = tk.Checkbutton(
            runtime_mode_card,
            text="Keep live streaming visible during runtime",
            variable=live_preview_var,
            onvalue=True,
            offvalue=False,
            bg=TK_CARD,
            fg=TK_TEXT,
            activebackground=TK_CARD,
            activeforeground=TK_TEXT,
            selectcolor=TK_FIELD,
            highlightthickness=0,
            font=self.font_body,
            anchor="w",
        )
        preview_checkbox.pack(anchor="w")
        ttk.Label(
            runtime_mode_card,
            text="When enabled, the runtime keeps the RTSP stream open for viewing while AI still analyzes a fresh photo every 10 seconds.",
            style="Hint.TLabel",
            wraplength=760,
            justify="left",
        ).pack(anchor="w", pady=(8, 0))

        footer = ttk.Frame(card, style="Card.TFrame")
        footer.pack(fill="x", pady=(18, 0))
        ttk.Label(footer, textvariable=status_var, style="Hint.TLabel", wraplength=700, justify="left").pack(side="left", anchor="w")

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
                self.show_logged_error("Scan Error", "LAN discovery failed.", exc=exc, parent=dialog)
                status_var.set("LAN scan failed. You can still connect directly with RTSP.")
                return

            dialog.config(cursor="")
            discovered_devices.clear()
            discovered_devices.extend(devices)
            populate_tree(discovered_devices)

            if discovered_devices:
                tree.selection_set("0")
                tree.focus("0")
                status_var.set(f"Found {len(discovered_devices)} camera candidate(s). Select one and connect.")
            else:
                status_var.set("No camera candidates found on the current LAN. You can still connect directly with RTSP.")

        def connect_selected():
            selection = tree.selection()
            if not selection:
                messagebox.showinfo("No Camera Selected", "Select a discovered camera first.", parent=dialog)
                return

            selected_devices = []
            try:
                for item_id in selection:
                    selected_devices.append(discovered_devices[int(item_id)])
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

            status_var.set(f"Validating {len(selected_devices)} selected camera(s)...")
            dialog.config(cursor="watch")
            dialog.update_idletasks()

            def connect_selected_devices(logger):
                connections = []
                failures = []
                total = len(selected_devices)

                for index, device in enumerate(selected_devices, start=1):
                    label = device.get("display_name") or device.get("ip") or f"Camera {index}"
                    logger(
                        f"[{index}/{total}] Connecting to {label} ({device.get('ip', 'unknown')})",
                        f"Validating camera {index} of {total}...",
                    )

                    cap = None
                    try:
                        cap, frame, resolved_rtsp = self.connect_discovered_camera(device, username, password, rtsp_port, logger)
                        if cap is None or frame is None:
                            raise RuntimeError("No frame returned from the camera stream.")

                        resolution = {"width": int(frame.shape[1]), "height": int(frame.shape[0])}
                        connections.append(
                            {
                                "method": "lan_discovery",
                                "rtsp_url": resolved_rtsp,
                                "resolution": resolution,
                                "live_preview_enabled": bool(live_preview_var.get()),
                                "meta": {
                                    "camera_ip": device.get("ip", ""),
                                    "display_name": device.get("display_name", f"Camera {device.get('ip', '')}"),
                                    "vendor": device.get("vendor", ""),
                                    "source": device.get("source", ""),
                                    "ports": device.get("ports", []),
                                },
                            }
                        )
                    except Exception as exc:
                        failures.append(
                            {
                                "display_name": label,
                                "ip": device.get("ip", ""),
                                "error": f"{exc.__class__.__name__}: {exc}",
                            }
                        )
                    finally:
                        try:
                            if cap is not None:
                                cap.release()
                        except Exception:
                            pass

                return {"connections": connections, "failures": failures}

            try:
                batch_result = self.run_activity_task(
                    dialog,
                    "Camera Connect",
                    f"Connecting to {len(selected_devices)} selected camera(s)...",
                    connect_selected_devices,
                    timeout_seconds=max(CONNECT_ACTIVITY_TIMEOUT_SECONDS, CONNECT_ACTIVITY_TIMEOUT_SECONDS * len(selected_devices)),
                )
            except Exception as exc:
                dialog.config(cursor="")
                self.show_logged_error(
                    "Connection Failed",
                    "Could not validate the selected camera streams.",
                    exc=exc,
                    parent=dialog,
                    context="Selected camera batch connect",
                )
                status_var.set("Selected camera validation failed. Try again or connect directly with RTSP.")
                return

            dialog.config(cursor="")
            connections = batch_result.get("connections", [])
            failures = batch_result.get("failures", [])
            if not connections:
                failure_lines = [f"- {item['display_name']} ({item['ip']}): {item['error']}" for item in failures[:8]]
                details = "\n".join(failure_lines) if failure_lines else "No camera could be validated."
                messagebox.showerror(
                    "Connection Failed",
                    "Could not open any of the selected camera streams.\n\n" + details,
                    parent=dialog,
                )
                status_var.set("No selected cameras could be added. Check credentials and RTSP access.")
                return

            result["connections"] = connections
            if failures:
                failure_lines = [f"- {item['display_name']} ({item['ip']}): {item['error']}" for item in failures[:8]]
                messagebox.showwarning(
                    "Some Cameras Failed",
                    f"Added {len(connections)} camera(s), but {len(failures)} could not be validated.\n\n" + "\n".join(failure_lines),
                    parent=dialog,
                )
            dialog.destroy()

        def connect_manual_rtsp():
            rtsp_url = manual_rtsp_var.get().strip()
            if not rtsp_url:
                messagebox.showerror("Missing RTSP URL", "Enter the RTSP URL first.", parent=dialog)
                return

            status_var.set("Validating RTSP stream...")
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
                self.show_logged_error(
                    "RTSP Connection Failed",
                    "Could not open the RTSP stream.",
                    exc=exc,
                    parent=dialog,
                    context=f"RTSP URL: {rtsp_url}",
                )
                status_var.set("RTSP connection failed. Please verify the stream URL.")
                return

            dialog.config(cursor="")
            if cap is None or frame is None:
                self.show_logged_error(
                    "RTSP Connection Failed",
                    "Could not open the RTSP stream.",
                    parent=dialog,
                    context=f"RTSP URL: {rtsp_url}",
                )
                status_var.set("RTSP connection failed. Please verify the stream URL.")
                return

            resolution = {"width": int(frame.shape[1]), "height": int(frame.shape[0])}
            cap.release()
            result["method"] = "manual_rtsp"
            result["rtsp_url"] = resolved_rtsp
            result["resolution"] = resolution
            result["live_preview_enabled"] = bool(live_preview_var.get())
            result["meta"] = {
                "camera_ip": self.extract_ip_from_text(rtsp_url),
                "display_name": "RTSP Stream",
                "vendor": "",
                "ports": [],
                "source": "manual_rtsp",
            }
            dialog.destroy()

        dialog.protocol("WM_DELETE_WINDOW", dialog.destroy)
        dialog.bind("<Return>", lambda _: connect_manual_rtsp() if notebook.index(notebook.select()) == 1 else connect_selected())
        dialog.bind("<Escape>", lambda _: dialog.destroy())
        dialog.grab_set()
        dialog.lift()
        self.center_window(dialog, 980, 860)
        self.root.wait_window(dialog)
        if isinstance(result.get("connections"), list):
            return result["connections"]
        return result or None

    def ensure_model_ready(self):
        model_path = self.model_path_var.get().strip()
        if not model_path:
            return True

        if self.model_info and self.model_info.get("path") == model_path:
            return True

        if os.path.exists(model_path):
            return True

        should_load = messagebox.askyesno(
            "Register Model",
            "A model path is selected but not registered yet. Validate it now before starting the runtime?",
            parent=self.root,
        )
        if not should_load:
            return False

        self.load_selected_model()
        return self.model is not None

    def ensure_inference_backend_ready(self):
        model_path = self.model_path_var.get().strip()
        if not model_path:
            self.inference_backend = None
            self.inference_backend_path = ""
            return None

        if self.inference_backend is not None and self.inference_backend_path == model_path:
            return self.inference_backend

        backend = self.run_activity_task(
            self.root,
            "Inference Backend",
            "Loading the real .pt model for runtime inference...",
            lambda logger: RuntimeModelBackend.load(model_path, logger),
            timeout_seconds=180,
        )
        self.inference_backend = backend
        self.inference_backend_path = model_path
        self.home_status_var.set(
            f"Inference backend ready: {os.path.basename(model_path)} | {backend.decoder_mode} | {backend.input_width}x{backend.input_height}"
        )
        return backend

    def run_dashboard(self):
        if not self.cameras:
            messagebox.showerror("No Cameras Added", "Add at least one camera before running the runtime dashboard.", parent=self.root)
            return

        if not self.ensure_model_ready():
            self.home_status_var.set("Runtime start cancelled.")
            return

        try:
            inference_backend = self.ensure_inference_backend_ready()
        except Exception as exc:
            self.home_status_var.set("Runtime start cancelled.")
            self.show_logged_error(
                "Inference Backend Failed",
                "Could not prepare the inference backend.",
                exc=exc,
                parent=self.root,
                context=f"Model path: {self.model_path_var.get().strip()}",
            )
            return

        workers = [CameraStreamWorker(camera, inference_backend=inference_backend) for camera in self.cameras]
        for worker in workers:
            worker.start()

        self.root.withdraw()
        cv2.namedWindow(self.runtime_window_name, cv2.WINDOW_AUTOSIZE)

        try:
            while True:
                tile_w, tile_h = self.get_tile_size(len(workers))
                tiles = []
                for worker in workers:
                    live_frame, snapshot_frame, status, last_frame_at, last_snapshot_at, last_shape, detections, inference_status, last_inference_at = worker.get_snapshot()
                    tiles.append(
                        self.render_camera_tile(
                            worker.camera_spec,
                            live_frame,
                            snapshot_frame,
                            status,
                            last_frame_at,
                            last_snapshot_at,
                            last_shape,
                            detections,
                            inference_status,
                            last_inference_at,
                            tile_w,
                            tile_h,
                        )
                    )

                dashboard = self.compose_dashboard(tiles, len(workers))
                cv2.imshow(self.runtime_window_name, dashboard)

                key = cv2.waitKey(1) & 0xFF
                if key in (27, ord("q")):
                    break

                try:
                    if cv2.getWindowProperty(self.runtime_window_name, cv2.WND_PROP_VISIBLE) < 1:
                        break
                except cv2.error:
                    break
        finally:
            for worker in workers:
                worker.stop()

            try:
                cv2.destroyWindow(self.runtime_window_name)
            except cv2.error:
                pass
            try:
                cv2.destroyAllWindows()
            except cv2.error:
                pass

            self.root.deiconify()
            self.root.lift()
            self.home_status_var.set("Runtime stopped. You can adjust cameras or model selection and run again.")

    def get_tile_size(self, camera_count):
        if camera_count == 1:
            tile_w = 980
        elif camera_count == 2:
            tile_w = 700
        elif camera_count <= 4:
            tile_w = 560
        elif camera_count <= 6:
            tile_w = 440
        else:
            tile_w = 360
        return tile_w, int(tile_w * 9 / 16)

    def compose_dashboard(self, tiles, camera_count):
        cols = min(3, max(1, math.ceil(math.sqrt(camera_count))))
        rows = int(math.ceil(camera_count / cols))
        gap = 22
        margin = 22
        header_h = 90

        tile_h, tile_w = tiles[0].shape[:2]
        canvas_w = margin * 2 + cols * tile_w + (cols - 1) * gap
        canvas_h = header_h + margin + rows * tile_h + (rows - 1) * gap + margin
        canvas = np.full((canvas_h, canvas_w, 3), COLOR_CANVAS_BG, dtype=np.uint8)

        cv2.putText(canvas, "Wavetech Multi-Camera Runtime", (margin, 38), cv2.FONT_HERSHEY_SIMPLEX, 1.0, COLOR_TEXT, 2, cv2.LINE_AA)

        model_label = "No model loaded"
        if self.model_info:
            model_label = os.path.basename(self.model_info["path"])
        detector_label = "Streaming only"
        if self.inference_backend is not None:
            detector_label = f"Snapshot AI: {self.inference_backend.decoder_mode} every {int(DEFAULT_SNAPSHOT_INTERVAL_SECONDS)}s"
        subtitle = f"Cameras: {camera_count} | Model: {model_label} | {detector_label} | Controls: Q or Esc to exit runtime"
        cv2.putText(canvas, subtitle, (margin, 68), cv2.FONT_HERSHEY_SIMPLEX, 0.56, COLOR_TEXT_MUTED, 1, cv2.LINE_AA)

        for index, tile in enumerate(tiles):
            row = index // cols
            col = index % cols
            x = margin + col * (tile_w + gap)
            y = header_h + row * (tile_h + gap)
            canvas[y:y + tile_h, x:x + tile_w] = tile

        return canvas

    def render_camera_tile(
        self,
        camera,
        live_frame,
        snapshot_frame,
        status,
        last_frame_at,
        last_snapshot_at,
        last_shape,
        detections,
        inference_status,
        last_inference_at,
        tile_w,
        tile_h,
    ):
        tile = np.full((tile_h, tile_w, 3), COLOR_SURFACE, dtype=np.uint8)
        cv2.rectangle(tile, (0, 0), (tile_w - 1, tile_h - 1), COLOR_BORDER, 1)

        header_h = 54
        footer_h = 84
        content_top = header_h + 8
        content_bottom = tile_h - footer_h - 10
        content_h = max(40, content_bottom - content_top)
        content_w = tile_w - 24

        cv2.rectangle(tile, (0, 0), (tile_w, header_h), COLOR_SURFACE_ALT, -1)
        cv2.putText(tile, camera["display_name"][:36], (14, 26), cv2.FONT_HERSHEY_SIMPLEX, 0.62, COLOR_TEXT, 2, cv2.LINE_AA)

        endpoint = camera["meta"].get("camera_ip") or self.sanitize_rtsp_url(camera["rtsp_url"])
        cv2.putText(tile, endpoint[:44], (14, 44), cv2.FONT_HERSHEY_SIMPLEX, 0.43, COLOR_TEXT_MUTED, 1, cv2.LINE_AA)

        live_preview_enabled = bool(camera.get("live_preview_enabled"))
        display_detections = detections
        if live_preview_enabled and live_frame is not None:
            display_frame = live_frame
            display_detections = []
        elif self.inference_backend is not None and snapshot_frame is not None:
            display_frame = snapshot_frame
        else:
            display_frame = live_frame

        if display_frame is not None:
            framed = self.draw_detections(camera, display_frame, display_detections)
            framed = self.fit_frame_to_box(framed, content_w, content_h)
            framed_h, framed_w = framed.shape[:2]
            x = (tile_w - framed_w) // 2
            y = content_top + (content_h - framed_h) // 2
            tile[y:y + framed_h, x:x + framed_w] = framed
        else:
            cv2.rectangle(tile, (12, content_top), (tile_w - 12, content_top + content_h), COLOR_CANVAS_BG, -1)
            if live_preview_enabled:
                waiting_title = "Waiting for stream"
                waiting_body = (
                    "Live preview stays open while AI analyzes one fresh photo every 10 seconds."
                    if self.inference_backend is not None
                    else "The worker will keep retrying the RTSP feed for live preview."
                )
            else:
                waiting_title = "Waiting for photo"
                waiting_body = "The camera wakes every 10 seconds, captures one photo, then disconnects again."
            cv2.putText(tile, waiting_title, (20, content_top + content_h // 2 - 8), cv2.FONT_HERSHEY_SIMPLEX, 0.72, COLOR_TEXT, 2, cv2.LINE_AA)
            cv2.putText(tile, waiting_body, (20, content_top + content_h // 2 + 22), cv2.FONT_HERSHEY_SIMPLEX, 0.46, COLOR_TEXT_MUTED, 1, cv2.LINE_AA)

        status_lower = status.lower()
        if status == "Live" or "photo mode" in status_lower:
            chip_color = COLOR_READY_FILL
            chip_text_color = COLOR_READY
        elif "failed" in status_lower or "lost" in status_lower:
            chip_color = hex_to_bgr("451A03")
            chip_text_color = hex_to_bgr("F59E0B")
        elif "taking photo" in status_lower or "connecting" in status_lower:
            chip_color = hex_to_bgr("1E293B")
            chip_text_color = COLOR_TEXT_MUTED
        else:
            chip_color = hex_to_bgr("3F1D2E")
            chip_text_color = hex_to_bgr("FDA4AF")

        chip_w = 148
        chip_x = tile_w - chip_w - 12
        chip_y = 13
        cv2.rectangle(tile, (chip_x, chip_y), (chip_x + chip_w, chip_y + 28), chip_color, -1)
        cv2.putText(tile, status[:22], (chip_x + 10, chip_y + 19), cv2.FONT_HERSHEY_SIMPLEX, 0.5, chip_text_color, 1, cv2.LINE_AA)

        if self.inference_backend is not None:
            ai_chip_color = hex_to_bgr("0B3B2E") if "detection" in inference_status.lower() else hex_to_bgr("1E293B")
            ai_chip_text = COLOR_READY if "detection" in inference_status.lower() else COLOR_TEXT_MUTED
            cv2.rectangle(tile, (12, 13), (176, 41), ai_chip_color, -1)
            cv2.putText(tile, inference_status[:24], (22, 32), cv2.FONT_HERSHEY_SIMPLEX, 0.48, ai_chip_text, 1, cv2.LINE_AA)

        homography_label = os.path.basename(camera["homography_path"]) if camera["homography_path"] else "No homography loaded"
        cv2.putText(tile, f"Homography: {homography_label[:42]}", (14, tile_h - 54), cv2.FONT_HERSHEY_SIMPLEX, 0.45, COLOR_TEXT_MUTED, 1, cv2.LINE_AA)

        if snapshot_frame is not None and self.inference_backend is not None:
            resolution_label = f"Analyzed photo: {snapshot_frame.shape[1]}x{snapshot_frame.shape[0]}"
        elif last_shape:
            resolution_prefix = "Live frame" if live_preview_enabled else "Captured photo"
            resolution_label = f"{resolution_prefix}: {last_shape[1]}x{last_shape[0]}"
        else:
            resolution = camera.get("resolution") or {}
            width = resolution.get("width", "?")
            height = resolution.get("height", "?")
            resolution_label = f"Validated at add time: {width}x{height}"
        cv2.putText(tile, resolution_label[:42], (14, tile_h - 16), cv2.FONT_HERSHEY_SIMPLEX, 0.45, COLOR_TEXT_MUTED, 1, cv2.LINE_AA)

        detection_summary = f"Detections: {len(detections)}"
        if detections:
            first_detection = detections[0]
            detection_summary = f"{first_detection['label']} {first_detection['score']:.2f}"
            geo = first_detection.get("geo")
            if geo:
                detection_summary += f" | {geo['latitude']:.6f}, {geo['longitude']:.6f}"
        cv2.putText(tile, detection_summary[:60], (14, tile_h - 35), cv2.FONT_HERSHEY_SIMPLEX, 0.44, COLOR_TEXT_MUTED, 1, cv2.LINE_AA)

        if live_frame is not None and last_frame_at > 0:
            age_seconds = max(0.0, time.time() - last_frame_at)
            freshness_label = "Live" if live_preview_enabled else "Capture"
            freshness = f"{freshness_label}: {age_seconds:.1f}s ago"
            cv2.putText(tile, freshness, (tile_w - 118, tile_h - 16), cv2.FONT_HERSHEY_SIMPLEX, 0.42, COLOR_TEXT_MUTED, 1, cv2.LINE_AA)
        if self.inference_backend is not None and snapshot_frame is not None and last_snapshot_at > 0:
            snapshot_age = max(0.0, time.time() - last_snapshot_at)
            cv2.putText(tile, f"Photo: {snapshot_age:.1f}s ago", (tile_w - 130, tile_h - 54), cv2.FONT_HERSHEY_SIMPLEX, 0.40, COLOR_TEXT_MUTED, 1, cv2.LINE_AA)
        if self.inference_backend is not None and last_inference_at > 0:
            inference_age = max(0.0, time.time() - last_inference_at)
            cv2.putText(tile, f"AI: {inference_age:.1f}s ago", (tile_w - 130, tile_h - 35), cv2.FONT_HERSHEY_SIMPLEX, 0.40, COLOR_TEXT_MUTED, 1, cv2.LINE_AA)

        return tile

    def get_camera_roi_polygon(self, camera):
        homography_data = camera.get("homography_data") or {}
        roi_mask = homography_data.get("roi_mask", {})
        if not isinstance(roi_mask, dict) or not roi_mask.get("ready"):
            return None

        points = []
        for point in roi_mask.get("points", []):
            if isinstance(point, dict):
                x_value = point.get("x")
                y_value = point.get("y")
            elif isinstance(point, (list, tuple)) and len(point) >= 2:
                x_value, y_value = point[0], point[1]
            else:
                continue

            try:
                points.append([int(round(float(x_value))), int(round(float(y_value)))])
            except (TypeError, ValueError):
                continue

        if len(points) < 3:
            return None
        return np.array(points, dtype=np.int32).reshape((-1, 1, 2))

    def draw_roi_overlay(self, camera, frame):
        polygon = self.get_camera_roi_polygon(camera)
        annotated = frame.copy()
        if polygon is None:
            return annotated

        overlay = annotated.copy()
        cv2.fillPoly(overlay, [polygon], COLOR_READY_FILL)
        cv2.addWeighted(overlay, 0.14, annotated, 0.86, 0, annotated)
        cv2.polylines(annotated, [polygon], True, COLOR_READY, 2, cv2.LINE_AA)
        for point in polygon.reshape(-1, 2):
            cv2.circle(annotated, tuple(point), 4, COLOR_READY, -1, cv2.LINE_AA)
        return annotated

    def draw_detection_label(self, image, x, y, color, title, coordinates_text=None):
        font = cv2.FONT_HERSHEY_SIMPLEX
        line_specs = [(title[:56], 0.58, 2)]
        if coordinates_text:
            line_specs.append((coordinates_text[:60], 0.68, 2))

        measured = []
        box_width = 0
        box_height = 12
        for text, scale, thickness in line_specs:
            (text_w, text_h), baseline = cv2.getTextSize(text, font, scale, thickness)
            measured.append((text, scale, thickness, text_w, text_h, baseline))
            box_width = max(box_width, text_w)
            box_height += text_h + baseline + 8

        box_x1 = max(0, x)
        box_x2 = min(image.shape[1] - 1, box_x1 + box_width + 18)
        box_y2 = max(28, y - 8)
        box_y1 = box_y2 - box_height
        if box_y1 < 0:
            box_y1 = 0
            box_y2 = min(image.shape[0] - 1, box_height)

        overlay = image.copy()
        cv2.rectangle(overlay, (box_x1, box_y1), (box_x2, box_y2), COLOR_SURFACE, -1, cv2.LINE_AA)
        cv2.addWeighted(overlay, 0.70, image, 0.30, 0, image)
        cv2.rectangle(image, (box_x1, box_y1), (box_x2, box_y2), color, 1, cv2.LINE_AA)

        cursor_y = box_y1 + 18
        for text, scale, thickness, _, text_h, baseline in measured:
            cv2.putText(image, text, (box_x1 + 8, cursor_y), font, scale, color, thickness, cv2.LINE_AA)
            cursor_y += text_h + baseline + 6

    def draw_detections(self, camera, frame, detections):
        if frame is None:
            return frame

        annotated = self.draw_roi_overlay(camera, frame)
        for detection in detections:
            x1, y1, x2, y2 = detection["bbox"]
            color = self.color_for_class(detection["class_id"])
            cv2.rectangle(annotated, (x1, y1), (x2, y2), color, 2)

            label = f"{detection['label']} {detection['score']:.2f}"
            coordinates_text = format_detection_coordinates(detection)
            self.draw_detection_label(annotated, x1, y1, color, label, coordinates_text=coordinates_text)

            anchor = detection.get("anchor_pixel") or detection.get("roi_anchor_pixel")
            if anchor:
                anchor_x = int(anchor["x"])
                anchor_y = int(anchor["y"])
                cv2.circle(annotated, (anchor_x, anchor_y), 4, color, -1)

        return annotated

    def color_for_class(self, class_id):
        return color_for_detection_class(class_id)

    def fit_frame_to_box(self, frame, max_width, max_height):
        frame_h, frame_w = frame.shape[:2]
        if frame_h <= 0 or frame_w <= 0:
            return np.full((max_height, max_width, 3), COLOR_CANVAS_BG, dtype=np.uint8)

        scale = min(max_width / frame_w, max_height / frame_h)
        new_w = max(1, int(frame_w * scale))
        new_h = max(1, int(frame_h * scale))
        return cv2.resize(frame, (new_w, new_h))

    def handle_close(self):
        try:
            cv2.destroyAllWindows()
        except cv2.error:
            pass
        self.root.destroy()

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    try:
        MultiCameraRuntime().run()
    except Exception as exc:
        log_path = write_error_log(
            "Fatal Runtime Error",
            "The application stopped because of an unexpected error.",
            exc=exc,
            prefix="fatal_error",
        )
        try:
            root = tk.Tk()
            root.withdraw()
            messagebox.showerror(
                "Fatal Runtime Error",
                "\n\n".join(
                    [
                        "The application stopped because of an unexpected error.",
                        f"{exc.__class__.__name__}: {exc}",
                        f"Saved error log:\n{log_path}",
                        format_log_listing(limit=ERROR_LOG_DIALOG_LIMIT),
                    ]
                ),
                parent=root,
            )
            root.destroy()
        except Exception:
            print(f"Fatal Runtime Error: {exc}")
            print(f"Saved error log: {log_path}")
            print(format_log_listing(limit=ERROR_LOG_DIALOG_LIMIT))
        raise
