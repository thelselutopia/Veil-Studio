#!/usr/bin/env python3
"""Local title cards for Veil Studio, drawn by the Bloodshot motion-graphics engine.

    python scripts/bloodshot_card.py --preset noir_title_sting --title "Rain on Canal Street" --out card.mp4
    python scripts/bloodshot_card.py --preset lower_third --title "Ada Vale" --subtitle "Witness" --dry-run

Three built-in templates are the only film source this ever compiles. User text reaches them as
checked string constants, never as code. --dry-run writes the generated .blood file and prints the
validated plan as JSON, without needing Bloodshot or a GPU.

Bloodshot only builds films that sit inside its own source tree. Cards are therefore built in a
private copy of the engine under the Studio cache, and the user's Bloodshot folder is only read.
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import unicodedata
from pathlib import Path
from typing import Any

STUDIO_ROOT = Path(__file__).resolve().parent.parent
FILM_PREFIX = "veil_card_"
FPS_CHOICES = (24, 30, 60)
DEFAULT_ACCENT = "#efbc6f"
LINE_LIMIT = 26

# Text fields are (name, required, longest). Controls are (default, lowest, highest).
PRESETS: dict[str, dict[str, Any]] = {
    "noir_title_sting": {
        "label": "Noir Title Sting", "duration": (2.0, 8.0, 4.0), "ext": ".mp4",
        "text": (("title", True, 48), ("subtitle", False, 60)),
        "controls": {"rain": (1.0, 0.0, 2.0), "glow": (1.0, 0.0, 2.0)},
    },
    "dossier_card": {
        "label": "Case Dossier Card", "duration": (2.0, 6.0, 4.0), "ext": ".mp4",
        "text": (("title", True, 52), ("subtitle", False, 24), ("case_id", True, 20)),
        "controls": {},
    },
    # WebM keeps the transparent background, so the plate can sit over a shot.
    "lower_third": {
        "label": "Documentary Lower-Third", "duration": (2.0, 6.0, 4.0), "ext": ".webm",
        "text": (("title", True, 40), ("subtitle", False, 56)),
        "controls": {},
    },
}
FIELD_LABELS = {"title": "Title", "subtitle": "Subtitle", "case_id": "Case ID"}
FIELDS = {"preset", "title", "subtitle", "case_id", "accent_color", "duration", "fps", "set"}

# Bold serif faces that ship with common systems. Without one, Bloodshot's own semibold is used.
SERIF_FONTS = (
    "/usr/share/fonts/noto/NotoSerif-Bold.ttf",
    "/usr/share/fonts/truetype/noto/NotoSerif-Bold.ttf",
    "/usr/share/fonts/google-noto/NotoSerif-Bold.ttf",
    "/usr/share/fonts/TTF/DejaVuSerif-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf",
    "/System/Library/Fonts/Supplemental/Georgia Bold.ttf",
)


class CardError(ValueError):
    """A card setting that cannot be used. The message is safe to show."""


# ---- Validation ----

# Latin letters, digits and plain punctuation. Quotes, backslashes, $ and braces are how
# text could leave a Blood string literal, so none of them are on the list.
SAFE_TEXT = re.compile(r"[A-Za-z0-9\u00c0-\u00d6\u00d8-\u00f6\u00f8-\u017f .,'!?&:;()/#+%\u2013\u2014\u2018\u2019\u201c\u201d\u2026-]*")


def clean_text(value: Any, field: str, limit: int, required: bool = False) -> str:
    label = FIELD_LABELS.get(field, field)
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise CardError(f"{label} must be text")
    if len(value) > 1000:
        raise CardError(f"{label} is too long (up to {limit} characters)")
    if any(unicodedata.category(c) in ("Cc", "Cs") for c in value):
        raise CardError(f"{label} contains a control character")
    text = unicodedata.normalize("NFC", value).strip()
    if text.startswith("-"):
        raise CardError(f"{label} cannot start with a dash")
    # Straight double quotes become typographic pairs, which mean nothing to the compiler.
    text = re.sub(r'(^|[\s(])"', "\\1\u201c", text).replace('"', "\u201d")
    text = re.sub(r" +", " ", text)
    if not SAFE_TEXT.fullmatch(text):
        raise CardError(f"{label} can use letters, numbers and simple punctuation only")
    if re.search(r"(^|/)\.\.(/|$)", text):
        raise CardError(f"{label} cannot contain a file path")
    if len(text) > limit:
        raise CardError(f"{label} is too long (up to {limit} characters)")
    if required and not any(c.isalnum() for c in text):
        raise CardError(f"Enter a {label if label == 'Case ID' else label.lower()}")
    return text


def clean_number(value: Any, label: str, low: float, high: float) -> float:
    if type(value) not in (int, float) or not low <= value <= high:
        raise CardError(f"{label} must be a number from {low:g} to {high:g}")
    return round(float(value), 3)


def clean_accent(value: Any) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"#[0-9A-Fa-f]{6}", value):
        raise CardError("Accent color must be a 6-digit hex color such as #efbc6f")
    return value.lower()


def make_plan(body: dict[str, Any]) -> dict[str, Any]:
    """Check every setting and fill in the defaults. Raises CardError with a plain message."""
    if not isinstance(body, dict) or body.keys() - FIELDS:
        raise CardError("Unexpected title card field")
    preset = body.get("preset")
    if not isinstance(preset, str) or preset not in PRESETS:
        raise CardError("Choose a title card template: " + ", ".join(PRESETS))
    spec = PRESETS[preset]
    text = {name: clean_text(body.get(name), name, limit, required) for name, required, limit in spec["text"]}
    for name in FIELD_LABELS.keys() - text.keys():
        if body.get(name) not in (None, ""):
            raise CardError(f"{spec['label']} does not use {FIELD_LABELS[name]}")
    low, high, usual = spec["duration"]
    duration = clean_number(body.get("duration", usual), "Duration", low, high)
    fps = body.get("fps", 30)
    if type(fps) is not int or fps not in FPS_CHOICES:
        raise CardError("Frame rate must be 24, 30 or 60")
    controls = body.get("set", {})
    if not isinstance(controls, dict) or controls.keys() - spec["controls"].keys():
        raise CardError("Unknown control for this template")
    return {
        "preset": preset, "label": spec["label"], **text,
        "accent_color": clean_accent(body.get("accent_color", DEFAULT_ACCENT)),
        "duration": duration, "fps": fps, "ext": spec["ext"],
        "set": {name: clean_number(controls.get(name, usual), name.title(), low, high)
                for name, (usual, low, high) in spec["controls"].items()},
    }


# ---- Film source ----

def blood_string(text: str) -> str:
    """A Blood string literal. Escapes anyway, so a wider text rule could never become an injection."""
    if any(ord(c) < 32 for c in text):
        raise CardError("Text contains a control character")
    return '"' + re.sub(r'([\\"$])', r"\\\1", text) + '"'


def blood_float(value: float) -> str:
    if not math.isfinite(value):
        raise CardError("Expected a finite number")
    return f"{value:.3f}"


def rgb(hex_color: str) -> tuple[int, int, int]:
    return tuple(int(hex_color[i:i + 2], 16) for i in (1, 3, 5))


def luminance(color) -> float:
    linear = [c / 3294.6 if c <= 10 else ((c / 255 + 0.055) / 1.055) ** 2.4 for c in color]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast(a, b) -> float:
    x, y = sorted((luminance(a), luminance(b)))
    return (y + 0.05) / (x + 0.05)


def readable(color, ground, target: float = 4.6):
    """The accent, moved toward black or white only as far as text on this ground needs."""
    goal = 0 if luminance(ground) > 0.18 else 255
    for step in range(101):
        shade = tuple(round(c + (goal - c) * step / 100) for c in color)
        if contrast(shade, ground) >= target:
            return shade
    return (goal,) * 3


def split_line(text: str, always: bool = False) -> tuple[str, str]:
    """Two halves of about equal length, broken between words. One word is cut in the middle."""
    words = text.split()
    if len(words) == 1:
        middle = (len(text) + 1) // 2
        return (text[:middle], text[middle:]) if always else (text, "")
    if not always and len(text) <= LINE_LIMIT:
        return text, ""
    cuts = [(" ".join(words[:i]), " ".join(words[i:])) for i in range(1, len(words))]
    return min(cuts, key=lambda pair: abs(len(pair[0]) - len(pair[1])))


INK = (9, 12, 17)
PAPER = (226, 214, 188)


def constants(plan: dict[str, Any]) -> list[str]:
    accent = rgb(plan["accent_color"])
    dark_ground = (18, 21, 27)
    font = next((p for p in SERIF_FONTS if Path(p).is_file()), "")
    text = {"TITLE": plan["title"], "SUBTITLE": plan["subtitle"]}
    if plan["preset"] == "noir_title_sting":
        text["TITLE_A"], text["TITLE_B"] = split_line(plan["title"].upper(), always=True)
        text["SUBTITLE"] = plan["subtitle"].upper()
    elif plan["preset"] == "dossier_card":
        text["TITLE_A"], text["TITLE_B"] = split_line(plan["title"])
        text["SUBTITLE"] = plan["subtitle"].upper()
        text["CASE_ID"] = plan["case_id"].upper()
    text["FONT"] = font
    colors = {
        "INK": INK, "PAPER": PAPER, "BONE": (244, 236, 218), "PLATE": dark_ground, "ACCENT": accent,
        "ACCENT_ON_DARK": readable(accent, dark_ground), "ACCENT_ON_PAPER": readable(accent, PAPER),
    }
    lines = [f"priv const {name}: str = {blood_string(value)}" for name, value in text.items()]
    lines += [f"priv const {name}: ui.Color = ui.Color.srgb({r}u8, {g}u8, {b}u8, 1.0)"
              for name, (r, g, b) in colors.items()]
    lines += [f"priv const {name.upper()}: f32 = {blood_float(value)}" for name, value in plan["set"].items()]
    lines.append(f"priv const LENGTH_MS: u64 = {round(plan['duration'] * 1000)}")
    return lines


# Shared by every template: measured type that shrinks to its slot, and the film entry point.
COMMON = r"""
priv const SERIF: u8 = 16u8

priv fn glide(t: u64, at_ms: u64, dur_ms: u64) -> f32 {
    let left = 1.0 - bloodshot.ramp(t, bloodshot.ms(at_ms), bloodshot.ms(dur_ms))
    1.0 - left * left * left
}

/// One measured line of type, set as large as `size` allows inside `room` points.
@derive(Copy)
pub struct Line { pub pt: f32, pub w: f32, pub face: u8 }

priv fn advance(text: str, pt: f32, face: u8) -> f32 needs { bloodshot.TextHost } {
    if face >= ui.FACE_USER {
        if bloodshot.FaceTable.measure(face) is .Some(table) { return table.advance(text, pt) }
    }
    bloodshot.exact_advance(text, pt, face)
}

priv fn Line.fit(text: str, size: f32, room: f32, face: u8) -> Line needs { bloodshot.TextHost } {
    let w = advance(text, size, face)
    let pt = if w > room { size * room / w } else { size }
    Line { pt, w: advance(text, pt, face), face }
}

/// Draw a line centered on `cy`, with its left edge at `x`.
priv fn Line.draw(
    line: Line, mut stage: bloodshot.Stage, mut v: ui.View<bloodshot.PreviewMsg>,
    key: str, text: str, x: f32, cy: f32, ink: ui.Color,
) {
    if text.len == 0 { return }
    let w = line.w * (if line.face >= ui.FACE_USER { 1.04 } else { 1.15 }) + 8.0
    let h = bloodshot.line_height(line.pt)
    let g = stage.place_at(mut v, key, x, cy - h * 0.5, w, h)
    let style = v.style(ui.Style { font: ui.Font.sized(line.pt, line.face), color: .Some(ink) })
    v.text_box("t", text, ui.Sizing.Fixed { pt: w }, ui.Sizing.Fixed { pt: h }, style)
    v.end(move g)
}

priv fn bar(mut v: ui.View<bloodshot.PreviewMsg>, key: str, x: f32, y: f32, w: f32, h: f32, ink: ui.Color) {
    if w > 0.2 && h > 0.2 {
        let _ = bloodshot.draw_panel_spec(mut v, key, ui.Rect.new(x, y, w, h), bloodshot.PanelSpec { fill: ink })
    }
}

priv fn curtain(mut stage: bloodshot.Stage, mut v: ui.View<bloodshot.PreviewMsg>, amount: f32) {
    if amount <= 0.005 { return }
    stage.layer_begin(v, bloodshot.gpu.LayerTransform { opacity: amount })
    let black = bloodshot.PanelSpec { fill: ui.Color.srgb(0u8, 0u8, 0u8, 1.0) }
    let _ = bloodshot.draw_panel_spec(mut v, "curtain", stage.canvas, black)
    stage.layer_end(v)
}

priv fn build_scene() -> bloodshot.Scene<Card> needs { std.sys.Fs, bloodshot.TextHost } fails { bloodshot.Error } {
    let loaded = bloodshot.register_font_file(FONT, SERIF)
    let fonts: Vec<bloodshot.FontSpec> = if loaded {
        [bloodshot.FontSpec { slot: SERIF, spec: FONT, weight: 3u8 }]
    } else { [] }
    let rig = Card.new(if loaded { SERIF } else { ui.FACE_SEMIBOLD })
    let seq = bloodshot.Seq.new()
    let _ = seq.beat("Card")
    seq.seek(bloodshot.ms(LENGTH_MS))
    bloodshot.Scene<Card> {
        title: "Veil Studio title card", duration_ns: bloodshot.ms(LENGTH_MS), tl: seq.compile_timeline()?
        spec: bloodshot.CanvasSpec { deep: true, ..bloodshot.CanvasSpec.hd1080p60() }
        rig, auto_glide: true, fonts: move fonts, audio: []
    }
}

pub fn main() -> u8 {
    provide { bloodshot.FilmHost } {
        let params = try { bloodshot.FilmParams.parse(std.os.args())? } catch { u => return cli.report(u) }
        try {
            params.apply_cli_overrides()?
            match params.finish()? {
                .Some(opts) => bloodshot.run_scene_cli(build_scene()?, opts)
                .None => 0u8
            }
        } catch {
            e => { std.sys.Stdio.eprintln("Title card: ${e.detail}"); 1u8 }
        }
    }
}
"""

NOIR = r"""
priv const CY: f32 = 250.0
priv const GAP: f32 = 30.0
priv const ROOM: f32 = 780.0
priv const TEAR_MS: u64 = if LENGTH_MS > 4500 { 1000 } else { LENGTH_MS * 22 / 100 }
priv const FADE_MS: u64 = LENGTH_MS - 450

@derive(Copy)
pub struct Card { pub a: Line, pub b: Line, pub sub: Line, pub cx: f32 }

/// The title is centered as one line, so the tear sits wherever its two halves meet.
priv fn Card.new(serif: u8) -> Card needs { bloodshot.TextHost } {
    let full = advance(TITLE_A, 78.0, serif) + advance(TITLE_B, 78.0, serif)
    let pt = if full > ROOM { 78.0 * ROOM / full } else { 78.0 }
    let a = Line.fit(TITLE_A, pt, ROOM, serif)
    let b = Line.fit(TITLE_B, pt, ROOM, serif)
    Card {
        a, b, cx: 480.0 + (a.w - b.w) * 0.5
        sub: Line.fit(SUBTITLE, 17.0, 700.0, ui.FACE_MEDIUM)
    }
}

priv fn rainfall(mut v: ui.View<bloodshot.PreviewMsg>, now: f32) {
    if RAIN <= 0.01 { return }
    for i in 0..64 {
        let x = 14.0 + ((i * 59 + 17) % 932).to_f32()
        let speed = 420.0 + (i % 9).to_f32() * 46.0
        let y = 12.0 + ((now * speed + (i * 71).to_f32() * 1.19) % 470.0)
        let near = (i % 6) == 0
        let len: f32 = if near { 44.0 } else { 26.0 }
        let edge = ui.clamp01((y - 12.0) / 40.0) * ui.clamp01((482.0 - y) / 60.0)
        let a = ui.clamp01((if near { 0.15 } else { 0.08 }) * RAIN * edge)
        bar(mut v, "rain_${i}", x, y, if near { 1.1 } else { 0.7 }, len, ui.Color.srgb(168u8, 188u8, 214u8, a))
    }
}

/// A needle of light: stacked slivers, widest in the middle.
priv fn needle(mut v: ui.View<bloodshot.PreviewMsg>, key: str, cx: f32, half: f32, girth: f32, ink: ui.Color) {
    for i in 0..9 {
        let u = (i + 1).to_f32() / 9.0
        let w = (4.2 - 3.7 * u) * girth
        let h = half * 2.0 * u
        let fill = ui.Color { a: ui.clamp01(ink.a * (1.0 - 0.7 * u * u)), ..ink }
        let _ = bloodshot.draw_panel_spec(mut v, "${key}_${i}", ui.Rect.new(cx - w * 0.5, CY - h * 0.5, w, h),
            bloodshot.PanelSpec { radius: w * 0.5, fill })
    }
}

priv fn tear(mut stage: bloodshot.Stage, mut v: ui.View<bloodshot.PreviewMsg>, t: u64, cx: f32, open: f32) {
    if open <= 0.01 { return }
    let hit = bloodshot.flash(t, bloodshot.ms(TEAR_MS + 40), bloodshot.ms(420))
    let half = 172.0 * open
    stage.layer_begin(v, bloodshot.gpu.LayerTransform { opacity: open })
    needle(mut v, "aura", cx, half, 1.5 + 0.5 * hit, ACCENT)
    if hit > 0.02 {
        let w = 120.0 + 190.0 * hit
        bar(mut v, "glint", cx - w * 0.5, CY - 1.0, w, 2.0, bloodshot.with_alpha(ACCENT, 0.6 * hit))
    }
    if GLOW > 0.01 {
        stage.layer_effect(bloodshot.gpu.LayerEffect.glow(bloodshot.gpu.Glow {
            threshold: 0.06, knee: 0.08, tint: ACCENT, radius_px: 46.0, decay: 0.4
            intensity: 1.7 * GLOW * (1.0 + 0.4 * hit), alpha_falloff: 0.74
        }))
    }
    stage.layer_end(v)
    stage.layer_begin(v, bloodshot.gpu.LayerTransform { opacity: open })
    needle(mut v, "core", cx, half, 0.7, ui.Color.srgb(255u8, 248u8, 232u8, 1.0))
    stage.layer_end(v)
}

priv fn half_title(
    mut stage: bloodshot.Stage, mut v: ui.View<bloodshot.PreviewMsg>,
    key: str, text: str, line: Line, x: f32, slide: f32, u: f32, hot: f32,
) {
    if u <= 0.01 { return }
    stage.layer_begin(v, bloodshot.gpu.LayerTransform { tx: slide * (1.0 - u), opacity: u })
    line.draw(mut stage, mut v, key, text, x, CY, bloodshot.mix_color(BONE, ACCENT_ON_DARK, hot))
    stage.layer_effect(bloodshot.gpu.LayerEffect.drop_shadow(bloodshot.gpu.DropShadow {
        radius_px: 12.0, spread_px: 1.0, dy_px: 4.0, tint: ui.Color.srgb(0u8, 0u8, 0u8, 0.85)
    }))
    stage.layer_end(v)
}

impl bloodshot.Painter for Card {
    fn draw(c: Card, sample: bloodshot.Sample, mut stage: bloodshot.Stage, mut v: ui.View<bloodshot.PreviewMsg>) {
        let t = sample.t_ns
        let now = bloodshot.secs(t)
        let root = v.style(ui.Style { bg: .Some(INK) })
        v.stack("root", ui.Box { style: root, w: ui.Sizing.Fill, h: ui.Sizing.Fill }) { mut v =>
            stage.set_cinema_grade(bloodshot.gpu.CinemaGrade {
                vignette: 0.34, grain: 0.012, ..bloodshot.gpu.CinemaGrade.none()
            })
            let sky = ui.Color.srgb(20u8, 28u8, 42u8, 1.0)
            let lit = bloodshot.mix_color(INK, ACCENT, 0.05 * bloodshot.ramp(t, bloodshot.ms(TEAR_MS), bloodshot.ms(600)))
            stage.fill_quad_gradient(ui.canvas.Pt.new(-12.0, -12.0), ui.canvas.Pt.new(972.0, -12.0),
                ui.canvas.Pt.new(972.0, 552.0), ui.canvas.Pt.new(-12.0, 552.0), sky, sky, lit, lit, 1.0)
            // Loose marks draw under the gradient, so the rain gets a layer of its own.
            stage.layer_begin(v, bloodshot.gpu.LayerTransform.identity())
            rainfall(mut v, now)
            stage.layer_end(v)
            tear(mut stage, mut v, t, c.cx, glide(t, TEAR_MS, 380))
            let warm = 0.65 * bloodshot.flash(t, bloodshot.ms(TEAR_MS + 160), bloodshot.ms(620))
            half_title(mut stage, mut v, "title_a", TITLE_A, c.a, c.cx - GAP - c.a.w, 22.0, glide(t, TEAR_MS + 130, 560), warm)
            half_title(mut stage, mut v, "title_b", TITLE_B, c.b, c.cx + GAP, -22.0, glide(t, TEAR_MS + 130, 560), warm)
            let sub = glide(t, TEAR_MS + 430, 480)
            if SUBTITLE.len > 0 && sub > 0.01 {
                stage.layer_begin(v, bloodshot.gpu.LayerTransform { opacity: sub })
                c.sub.draw(mut stage, mut v, "sub", SUBTITLE, 480.0 - c.sub.w * 0.5, 458.0, ACCENT_ON_DARK)
                stage.layer_end(v)
            }
            curtain(mut stage, mut v, glide(t, FADE_MS, 400))
        }
    }
}
"""

DOSSIER = r"""
priv const X: f32 = 150.0
priv const Y: f32 = 104.0
priv const W: f32 = 660.0
priv const H: f32 = 352.0
priv const LEFT: f32 = 194.0
priv const STAMP_MS: u64 = if LENGTH_MS > 3400 { 1500 } else { LENGTH_MS * 44 / 100 }
priv const FADE_MS: u64 = LENGTH_MS - 350

@derive(Copy)
pub struct Card { pub id: Line, pub a: Line, pub b: Line, pub label: Line, pub stamp: Line }

priv fn Card.new(serif: u8) -> Card needs { bloodshot.TextHost } {
    let a = Line.fit(TITLE_A, 50.0, 572.0, serif)
    let b = Line.fit(TITLE_B, 50.0, 572.0, serif)
    let pt = if TITLE_B.len > 0 && b.pt < a.pt { b.pt } else { a.pt }
    Card {
        id: Line.fit(CASE_ID, 19.0, 250.0, ui.FACE_BOLD)
        a: Line.fit(TITLE_A, pt, 572.0, serif)
        b: Line.fit(TITLE_B, pt, 572.0, serif)
        label: Line.fit("CASE FILE", 13.0, 200.0, ui.FACE_SEMIBOLD)
        stamp: Line.fit(SUBTITLE, 27.0, 250.0, ui.FACE_BOLD)
    }
}

impl bloodshot.Painter for Card {
    fn draw(c: Card, sample: bloodshot.Sample, mut stage: bloodshot.Stage, mut v: ui.View<bloodshot.PreviewMsg>) {
        let t = sample.t_ns
        let root = v.style(ui.Style { bg: .Some(INK) })
        v.stack("root", ui.Box { style: root, w: ui.Sizing.Fill, h: ui.Sizing.Fill }) { mut v =>
            stage.set_cinema_grade(bloodshot.gpu.CinemaGrade {
                vignette: 0.3, grain: 0.012, ..bloodshot.gpu.CinemaGrade.none()
            })
            let lamp = bloodshot.mix_color(INK, ACCENT, 0.12)
            stage.fill_quad_gradient(ui.canvas.Pt.new(-12.0, -12.0), ui.canvas.Pt.new(972.0, -12.0),
                ui.canvas.Pt.new(972.0, 552.0), ui.canvas.Pt.new(-12.0, 552.0), lamp, INK, INK, INK, 1.0)

            // The folder slides onto the desk, then its lines print in order.
            let land = glide(t, 0, 460)
            let sink = 26.0 * (1.0 - land)
            let folder = ui.Color.srgb(196u8, 178u8, 142u8, 1.0)
            let soot = ui.Color.srgb(28u8, 26u8, 24u8, 1.0)
            stage.layer_begin(v, bloodshot.gpu.LayerTransform { ty: sink, opacity: land })
            let _ = bloodshot.draw_panel_spec(mut v, "tab", ui.Rect.new(X, Y - 34.0, 300.0, 60.0),
                bloodshot.PanelSpec { radius: 9.0, fill: folder })
            let _ = bloodshot.draw_panel_spec(mut v, "folder", ui.Rect.new(X, Y - 2.0, W, H + 8.0),
                bloodshot.PanelSpec { radius: 6.0, fill: folder })
            let _ = bloodshot.draw_panel_spec(mut v, "sheet", ui.Rect.new(X + 8.0, Y + 6.0, W - 16.0, H - 8.0),
                bloodshot.PanelSpec { radius: 3.0, fill: PAPER })
            c.id.draw(mut stage, mut v, "id", CASE_ID, X + 24.0, Y - 17.0, soot)
            stage.layer_effect(bloodshot.gpu.LayerEffect.drop_shadow(bloodshot.gpu.DropShadow {
                radius_px: 26.0, spread_px: 0.0, dy_px: 14.0, tint: ui.Color.srgb(0u8, 0u8, 0u8, 0.7)
            }))
            stage.layer_end(v)

            stage.layer_begin(v, bloodshot.gpu.LayerTransform { ty: sink, opacity: land })
            c.label.draw(mut stage, mut v, "label", "CASE FILE", LEFT, Y + 38.0, ACCENT_ON_PAPER)
            bar(mut v, "rule", LEFT, Y + 54.0, 572.0 * glide(t, 260, 520), 2.5, ACCENT_ON_PAPER)
            stage.layer_end(v)

            let one = glide(t, 380, 460)
            let two = glide(t, 500, 460)
            let mid = Y + (if TITLE_B.len > 0 { 98.0 } else { 122.0 })
            if one > 0.01 {
                stage.layer_begin(v, bloodshot.gpu.LayerTransform { ty: 10.0 * (1.0 - one), opacity: one })
                c.a.draw(mut stage, mut v, "title_a", TITLE_A, LEFT, mid, soot)
                stage.layer_end(v)
            }
            if TITLE_B.len > 0 && two > 0.01 {
                stage.layer_begin(v, bloodshot.gpu.LayerTransform { ty: 10.0 * (1.0 - two), opacity: two })
                c.b.draw(mut stage, mut v, "title_b", TITLE_B, LEFT, mid + c.b.pt * 1.16, soot)
                stage.layer_end(v)
            }

            // Typed lines with a few words struck out.
            stage.layer_begin(v, bloodshot.gpu.LayerTransform { opacity: land })
            let rows: [f32; 5] = [520.0, 548.0, 300.0, 268.0, 210.0]
            for i in 0..5 {
                let u = glide(t, 640 + i * 90, 420)
                let y = Y + 206.0 + i.to_f32() * 24.0
                bar(mut v, "row_${i}", LEFT, y, rows[i] * u, 3.0, bloodshot.mix_color(PAPER, soot, 0.24))
                if i % 2 == 0 { bar(mut v, "struck_${i}", LEFT + 64.0, y - 5.0, 118.0 * u, 13.0, soot) }
            }
            stage.layer_end(v)

            // The stamp drops from above and stops dead on the page.
            let drop = bloodshot.ramp(t, bloodshot.ms(STAMP_MS), bloodshot.ms(130))
            if SUBTITLE.len > 0 && drop > 0.0 {
                let w = c.stamp.w + 40.0
                let cx = X + W - 44.0 - 145.0
                let cy = Y + H - 76.0
                let size = 1.0 + 0.5 * (1.0 - drop * drop)
                stage.layer_begin(v, bloodshot.gpu.LayerTransform {
                    sx: size, sy: size, anchor_x: cx, anchor_y: cy, rotate_deg: -7.0, opacity: drop * 0.92
                })
                let _ = bloodshot.draw_panel_spec(mut v, "stamp", ui.Rect.new(cx - w * 0.5, cy - 27.0, w, 54.0),
                    bloodshot.PanelSpec { radius: 5.0, border: ACCENT_ON_PAPER, border_w: 3.5 })
                c.stamp.draw(mut stage, mut v, "stamp_text", SUBTITLE, cx - c.stamp.w * 0.5, cy, ACCENT_ON_PAPER)
                stage.layer_end(v)
            }
            curtain(mut stage, mut v, glide(t, FADE_MS, 300))
        }
    }
}
"""

LOWER_THIRD = r"""
priv const X: f32 = 60.0
priv const Y: f32 = 392.0
priv const H: f32 = if SUBTITLE.len > 0 { 84.0 } else { 60.0 }
priv const EXIT_MS: u64 = LENGTH_MS - 520

@derive(Copy)
pub struct Card { pub name: Line, pub role: Line }

priv fn Card.new(_serif: u8) -> Card needs { bloodshot.TextHost } {
    Card {
        name: Line.fit(TITLE, 34.0, 620.0, ui.FACE_BOLD)
        role: Line.fit(SUBTITLE, 18.0, 620.0, ui.FACE_MEDIUM)
    }
}

/// The root stays unfilled: everything outside the plate is transparent.
impl bloodshot.Painter for Card {
    fn draw(c: Card, sample: bloodshot.Sample, mut stage: bloodshot.Stage, mut v: ui.View<bloodshot.PreviewMsg>) {
        let t = sample.t_ns
        let leave = 1.0 - glide(t, EXIT_MS + 120, 360)
        let post = glide(t, 0, 320) * leave
        let sweep = glide(t, 160, 520) * leave
        let text = (if c.name.w > c.role.w { c.name.w } else { c.role.w }) + 56.0
        v.stack("root", ui.Box { w: ui.Sizing.Fill, h: ui.Sizing.Fill }) { mut v =>
            stage.layer_begin(v, bloodshot.gpu.LayerTransform.identity())
            bar(mut v, "plate", X + 6.0, Y, text * sweep, H, bloodshot.with_alpha(PLATE, 0.9))
            bar(mut v, "post", X, Y + H * 0.5 * (1.0 - post), 6.0, H * post, ACCENT)
            stage.layer_end(v)

            let gone = 1.0 - bloodshot.ramp(t, bloodshot.ms(EXIT_MS), bloodshot.ms(200))
            let name = glide(t, 380, 420)
            if name * gone > 0.01 {
                stage.layer_begin(v, bloodshot.gpu.LayerTransform { tx: -14.0 * (1.0 - name), opacity: name * gone })
                c.name.draw(mut stage, mut v, "name", TITLE, X + 30.0, Y + 31.0, BONE)
                stage.layer_end(v)
            }
            let role = glide(t, 520, 420)
            if SUBTITLE.len > 0 && role * gone > 0.01 {
                stage.layer_begin(v, bloodshot.gpu.LayerTransform { tx: -14.0 * (1.0 - role), opacity: role * gone })
                c.role.draw(mut stage, mut v, "role", SUBTITLE, X + 30.0, Y + 63.0, ACCENT_ON_DARK)
                stage.layer_end(v)
            }
        }
    }
}
"""

TEMPLATES = {"noir_title_sting": NOIR, "dossier_card": DOSSIER, "lower_third": LOWER_THIRD}


def film_source(plan: dict[str, Any]) -> tuple[str, str]:
    """The film's name and its Blood source. The same plan always gives the same film."""
    body = "\n".join([*constants(plan), COMMON.rstrip(), TEMPLATES[plan["preset"]].rstrip(), ""])
    name = FILM_PREFIX + hashlib.sha256(body.encode()).hexdigest()[:16]
    return name, f"/// {plan['label']}, generated by Veil Studio.\nnamespace bloodshot.{name}\n\n{body}"


# ---- Bloodshot itself ----

def search_path() -> str:
    extra = [str(Path.home() / ".local" / "bin"), "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"]
    current = [p for p in os.environ.get("PATH", "").split(os.pathsep) if p]
    return os.pathsep.join(current + [p for p in extra if p not in current])


def is_project(root: Path) -> bool:
    return (root / "scripts" / "bloodshot").is_file() and (root / "workspace.blood").is_file() and (root / "src").is_dir()


def find_project(path: str | None = None) -> Path | None:
    """The Bloodshot folder: VEIL_STUDIO_BLOODSHOT_DIR first, then a `bloodshot` command on PATH."""
    configured = os.environ.get("VEIL_STUDIO_BLOODSHOT_DIR", "").strip()
    if configured:
        root = Path(configured).expanduser()
        return root.resolve() if is_project(root) else None
    command = shutil.which("bloodshot", path=path or search_path())
    root = Path(command).resolve().parent.parent if command else None
    return root if root and is_project(root) else None


def has_compiler(root: Path, path: str) -> bool:
    fixed = [os.environ.get("BLOOD_BIN", ""), *root.glob(".toolchain/*/bin/blood"),
             Path.home() / ".local/opt/blood-0.0.23/blood"]
    return (any(str(p) and os.access(p, os.X_OK) and Path(p).is_file() for p in fixed) or
            any(shutil.which(name, path=path) for name in ("blood-0.0.23", "blood")))


def status(path: str | None = None) -> dict[str, Any]:
    """Whether cards can be made here, with one plain sentence that never names a local folder."""
    path = path or search_path()
    root = find_project(path)
    if os.name != "posix" or not shutil.which("bash", path=path):
        detail = "Title cards need Linux or macOS with bash."
    elif root is None and os.environ.get("VEIL_STUDIO_BLOODSHOT_DIR", "").strip():
        detail = "VEIL_STUDIO_BLOODSHOT_DIR does not point to a Bloodshot folder."
    elif root is None:
        detail = "Install Bloodshot and set VEIL_STUDIO_BLOODSHOT_DIR to its folder."
    elif not (root / "pkg").is_dir() or not has_compiler(root, path):
        detail = "Finish the Bloodshot install: run its scripts/bloodshot setup command."
    elif not shutil.which("ffmpeg", path=path):
        detail = "Install ffmpeg so Bloodshot can save video."
    else:
        return {"ready": True, "detail": "Ready"}
    return {"ready": False, "detail": detail}


# ---- Rendering ----

ENGINE_PARTS = ("scripts", "src", "pkg", "tools", "assets", "workspace.blood")


def engine_files(root: Path) -> list[Path]:
    """What a build reads. Films the engine never mentions stay out, so a half-written one cannot break a card."""
    files = [root / "workspace.blood"]
    for part in ENGINE_PARTS[:-1]:
        files += [p for p in (root / part).rglob("*") if p.is_file()]
    examples = root / "src" / "examples"
    engine = "\n".join(p.read_text(encoding="utf-8", errors="replace") for p in files
                       if p.suffix == ".blood" and examples not in p.parents)
    mentioned = set(re.findall(r"\bbloodshot\.(\w+)\.", engine))

    def needed(path: Path) -> bool:
        if examples not in path.parents:
            return True
        inside = path.relative_to(examples).parts
        return (inside[1] if len(inside) > 2 else path.stem) in mentioned
    return sorted(filter(needed, files))


def sync_engine(root: Path, work: Path) -> Path:
    """A private engine copy, refreshed only when the installed one changes."""
    files = engine_files(root)
    digest = hashlib.sha256(str(root).encode())
    for path in files:
        info = path.stat()
        digest.update(f"{path.relative_to(root)}\0{info.st_size}\0{info.st_mtime_ns}\n".encode())
    engine, stamp = work / "engine", work / "engine.id"
    if engine.is_dir() and stamp.is_file() and stamp.read_text() == digest.hexdigest():
        return engine
    print("[titles] Preparing the Bloodshot engine. The first card takes about a minute longer.", flush=True)
    stamp.unlink(missing_ok=True)
    shutil.rmtree(engine, ignore_errors=True)
    for path in files:
        target = engine / path.relative_to(root)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
    if (root / ".toolchain").is_dir():
        (engine / ".toolchain").symlink_to(root / ".toolchain")
    stamp.write_text(digest.hexdigest())
    return engine


@contextlib.contextmanager
def locked(work: Path):
    """One card at a time per cache, including cards started by hand from a terminal."""
    import fcntl
    with (work / "lock").open("w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def render_command(engine: Path, name: str, plan: dict[str, Any], out: Path) -> list[str]:
    command = ["bash", str(engine / "scripts" / "bloodshot"), "render", name, str(out),
               "--fps", str(plan["fps"]), "--no-audio", "--no-verify"]
    return command + (["--transparent"] if plan["ext"] == ".webm" else [])


def render(plan: dict[str, Any], out: Path, work: Path) -> int:
    ready = status()
    root = find_project()
    if not ready["ready"] or root is None:
        print(f"[titles] {ready['detail']}", file=sys.stderr)
        return 3
    work.mkdir(parents=True, exist_ok=True)
    with locked(work):
        engine = sync_engine(root, work)
        films = engine / "src" / "examples" / "veil_studio"
        films.mkdir(parents=True, exist_ok=True)
        # A cancelled job can leave its film behind.
        for old in (*films.glob(FILM_PREFIX + "*"), *(engine / "target").glob(FILM_PREFIX + "*")):
            old.unlink()
        name, source = film_source(plan)
        (films / f"{name}.blood").write_text(source, encoding="utf-8")
        draft = engine / "target" / (name + plan["ext"])
        env = {**os.environ, "PATH": search_path(), "BLOOD_CACHE_DIR": str(work / "blood-cache")}
        print(f"[titles] Rendering {plan['label']}, {plan['duration']:g} s at {plan['fps']} fps", flush=True)
        code = subprocess.run(render_command(engine, name, plan, draft), cwd=engine, env=env,
                              stdin=subprocess.DEVNULL).returncode
        if code == 0 and not (draft.is_file() and draft.stat().st_size):
            print("[titles] Bloodshot finished without writing a video.", file=sys.stderr)
            code = 1
        if code == 0:
            # Only a finished film reaches the outputs folder.
            out.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(draft, out)
            print(f"[titles] Saved {out.name}", flush=True)
        return code


def parse_controls(pairs: list[str]) -> dict[str, float]:
    controls: dict[str, float] = {}
    for pair in pairs:
        match = re.fullmatch(r"([a-z]{1,20})=(\d{1,3}(?:\.\d{1,6})?)", pair)
        if not match or match[1] in controls:
            raise CardError("Write each control once as name=number, for example rain=1.5")
        controls[match[1]] = float(match[2])
    return controls


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Render a title card locally with Bloodshot ($0).", allow_abbrev=False)
    parser.add_argument("--preset", required=True)
    parser.add_argument("--title", required=True, help="Title, headline or name")
    parser.add_argument("--subtitle", default="", help="Subtitle, role, or the dossier's stamp")
    parser.add_argument("--case-id", default="", help="Dossier card only")
    parser.add_argument("--accent-color", default=DEFAULT_ACCENT)
    parser.add_argument("--duration", type=float)
    parser.add_argument("--fps", type=int, default=30)
    parser.add_argument("--set", action="append", default=[], metavar="NAME=VALUE", help="Noir sting: rain, glow (0 to 2)")
    parser.add_argument("--out", type=Path, help="Video to write")
    parser.add_argument("--work-dir", type=Path, help="Engine copy and build cache")
    parser.add_argument("--dry-run", action="store_true", help="Write the .blood file and print the plan. No render.")
    args = parser.parse_args(argv)
    try:
        body = {"preset": args.preset, "title": args.title, "subtitle": args.subtitle, "case_id": args.case_id,
                "accent_color": args.accent_color, "fps": args.fps, "set": parse_controls(args.set)}
        if args.duration is not None:
            body["duration"] = args.duration
        plan = make_plan(body)
        if args.out and args.out.suffix.lower() != plan["ext"]:
            raise CardError(f"{plan['label']} saves as {plan['ext']}")
        if not args.out and not args.dry_run:
            raise CardError("Choose an output file with --out")
    except CardError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 2
    workspace = Path(os.environ.get("VEIL_STUDIO_WORKSPACE", STUDIO_ROOT / "workspace")).expanduser()
    work = (args.work_dir or workspace / "cache" / "bloodshot").resolve()
    if args.dry_run:
        name, source = film_source(plan)
        drafts = work / "drafts"
        drafts.mkdir(parents=True, exist_ok=True)
        path = drafts / f"{name}.blood"
        path.write_text(source, encoding="utf-8")
        print(json.dumps({"ok": True, "dry_run": True, "film": name, "source": str(path), "plan": plan}))
        return 0
    return render(plan, args.out.resolve(), work)


if __name__ == "__main__":
    sys.exit(main())
