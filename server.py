import os
import re
import uuid
import asyncio
import subprocess
import tempfile
import shutil
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, UploadFile, File, Form, HTTPException
from fastapi.responses import HTMLResponse, FileResponse, JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from dotenv import load_dotenv

try:
    from google import genai
    from google.genai import types
except ImportError:
    genai = None
    types = None

import edge_tts

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent
WORK_ROOT = Path(tempfile.gettempdir()) / "samray_mobile_jobs"
WORK_ROOT.mkdir(parents=True, exist_ok=True)

PREFERRED_MODELS = [
    "gemini-2.5-flash",
    "gemini-2.5-flash-lite",
    "gemini-3-flash-preview",
    "gemini-2.5-pro",
]

VOICE_OPTIONS = {
    "auto-dialogue": "🎭 តួប្រុស & តួស្រី ស្វ័យប្រវត្តិ (Auto Dialogue)",
    "story-dynamic": "🎬 និទានរឿងសម្រាយ (Cinema Storyteller)",
    "km-KH-SreymomNeural": "🌸 ស្រី - ស្រីមុំ ទន់ភ្លន់ (Sreymom)",
    "sreymom-expressive": "✨ ស្រី - ស្រីមុំ រស់រវើក (Sreymom Expressive)",
    "km-KH-PisethNeural": "🎙️ ប្រុស - ពិសិដ្ឋ ធ្ងន់មាំ (Piseth)",
    "piseth-energetic": "⚡ ប្រុស - ពិសិដ្ឋ រហ័សរហួន (Piseth Energetic)",
}

app = FastAPI(title="SamrayReung Mobile Studio")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

def run_cmd(args):
    p = subprocess.run(
        args,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if p.returncode != 0:
        raise RuntimeError((p.stderr or p.stdout)[-1500:] or "FFmpeg failed")
    return p.stdout

def get_duration(path: Path) -> Optional[float]:
    try:
        out = run_cmd([
            "ffprobe", "-v", "error", "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1", str(path)
        ])
        val = float((out or "0").strip())
        return val if val > 0 else None
    except Exception:
        return None

def clean_line(line: str) -> str:
    s = re.sub(r"[ \t]+", " ", (line or "")).strip()
    s = s.replace("**", "").replace("__", "").strip()
    s = re.sub(
        r"^(?:\[?(?:តួស្រី|តួប្រុស|អ្នកនិទាន|តួអង្គស្រី|តួអង្គប្រុស)\]?|ស្រី|ប្រុស|អ្នកសម្រាយ|សម្រាយ|អ្នករៀបរាប់|និទាន)\s*[:：\-–—]\s*",
        "",
        s,
    ).strip()
    return s

def clean_khmer_script(raw: str) -> str:
    if not raw:
        return ""
    lines = []
    for ln in raw.replace("\r\n", "\n").split("\n"):
        c = clean_line(ln)
        if c:
            lines.append(c)
    return "\n\n".join(lines)

def parse_timed_lines(raw_text: str, offset_sec: float = 0.0):
    entries = []
    def _to_sec(ts: str) -> float:
        parts = [float(x) for x in ts.strip().split(":")]
        if len(parts) == 3:
            return parts[0] * 3600 + parts[1] * 60 + parts[2]
        if len(parts) == 2:
            return parts[0] * 60 + parts[1]
        return float(parts[0])

    ts_pat = r"(?:\d{1,2}:)?\d{1,2}:\d{2}(?:\.\d+)?"
    line_re = re.compile(
        rf"^[\-\*\•\s]*\[?({ts_pat})\s*[\-–~to]+\s*({ts_pat})\]?\s*(?:\[(M|F|MALE|FEMALE|N|NARRATOR)\]|(M|F|MALE|FEMALE)\s*[:：])?\s*(.+)$",
        re.IGNORECASE,
    )
    for line in raw_text.replace("\r\n", "\n").split("\n"):
        s = line.strip()
        if not s:
            continue
        m = line_re.match(s)
        if m:
            st = offset_sec + _to_sec(m.group(1))
            en = offset_sec + _to_sec(m.group(2))
            spk = (m.group(3) or m.group(4) or "").upper()
            gender = "male" if spk.startswith("M") else ("female" if spk.startswith("F") else None)
            txt = clean_line(m.group(5))
            if txt:
                if en <= st:
                    en = st + max(1.5, len(txt) * 0.08)
                entries.append({"start": max(0.0, st), "end": max(st + 0.5, en), "gender": gender, "text": txt})
        else:
            c = clean_line(s)
            if c:
                entries.append({"start": None, "end": None, "gender": None, "text": c})
    return entries

def resolve_voice(voice_id: str, idx: int, gender: Optional[str]):
    if voice_id == "auto-dialogue":
        if gender == "male" or (gender is None and idx % 2 == 0):
            return "km-KH-PisethNeural", "+0%", "-3Hz"
        return "km-KH-SreymomNeural", "+1%", "+2Hz"
    if voice_id == "story-dynamic":
        if gender == "female" or (gender is None and idx % 3 == 1):
            return "km-KH-SreymomNeural", "+1%", "+2Hz"
        return "km-KH-PisethNeural", "-2%", "-3Hz"
    if voice_id == "sreymom-expressive":
        return "km-KH-SreymomNeural", "+2%", "+3Hz"
    if voice_id == "piseth-energetic":
        return "km-KH-PisethNeural", "+2%", "-2Hz"
    if voice_id == "km-KH-SreymomNeural":
        return "km-KH-SreymomNeural", "+0%", "+1Hz"
    return "km-KH-PisethNeural", "-2%", "-3Hz"

def sanitize_tts(raw_txt: str) -> str:
    t = re.sub(r"[\U00010000-\U0010FFFF]", " ", str(raw_txt or ""))
    t = re.sub(r"[*#_~`<>{}\[\]|\\^]+", " ", t)
    t = re.sub(r"\.{2,}|…+", " ។ ", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t if re.search(r"[\u1780-\u17FFa-zA-Z0-9]", t) else ""

def build_atempo(speed_factor: float) -> Optional[str]:
    if abs(speed_factor - 1.0) < 1e-4:
        return None
    factors = []
    rem = float(speed_factor)
    while rem > 2.0:
        factors.append(2.0)
        rem /= 2.0
    while rem < 0.5:
        factors.append(0.5)
        rem /= 0.5
    factors.append(round(rem, 4))
    return ",".join(f"atempo={f}" for f in factors)

def discover_models(client):
    avail = []
    try:
        for m in client.models.list():
            name = (getattr(m, "name", "") or "").replace("models/", "").strip()
            if not name:
                continue
            if any(b in name.lower() for b in ["embedding", "imagen", "veo", "aqa", "tts", "1.0", "1.5"]):
                continue
            if "gemini" in name and ("flash" in name or "pro" in name) and name not in avail:
                avail.append(name)
    except Exception:
        pass
    ordered = [p for p in PREFERRED_MODELS if p in avail]
    for x in avail:
        if x not in ordered:
            ordered.append(x)
    return ordered or PREFERRED_MODELS

async def synth_segments(segments, voice_id: str, out_dir: Path):
    out_files = []
    for i, seg in enumerate(segments):
        txt = sanitize_tts(seg.get("text", ""))
        if not txt:
            continue
        v_id, r_str, p_str = resolve_voice(voice_id, i, seg.get("gender"))
        target = out_dir / f"seg_{i:04d}.mp3"
        try:
            comm = edge_tts.Communicate(txt, v_id, rate=r_str, pitch=p_str)
            await comm.save(str(target))
        except Exception:
            comm = edge_tts.Communicate(txt, "km-KH-SreymomNeural", rate="+0%", pitch="+0Hz")
            await comm.save(str(target))
        if target.exists() and target.stat().st_size > 200:
            out_files.append((i, seg, target))
    return out_files



def _fmt_srt_time(sec: float) -> str:
    ms = max(0, int(round(sec * 1000)))
    h = ms // 3600000
    ms %= 3600000
    m = ms // 60000
    ms %= 60000
    s = ms // 1000
    rem_ms = ms % 1000
    return f"{h:02d}:{m:02d}:{s:02d},{rem_ms:03d}"

def build_srt_from_timed(timed_entries) -> str:
    blocks = []
    idx = 1
    fallback_t = 0.0
    for item in timed_entries or []:
        txt = (item.get("text") or "").strip()
        if not txt:
            continue
        st = item.get("start")
        en = item.get("end")
        if st is None:
            st = fallback_t
        if en is None or en <= st:
            en = st + max(1.5, min(6.0, len(txt) * 0.08))
        fallback_t = en + 0.15
        blocks.append(f"{idx}\n{_fmt_srt_time(float(st))} --> {_fmt_srt_time(float(en))}\n{txt}\n")
        idx += 1
    return "\n".join(blocks)

def check_optional_license(license_key: str):
    db_url = os.getenv("FIREBASE_DB_URL", "").strip().rstrip("/")
    require_flag = os.getenv("REQUIRE_LICENSE_KEY", "false").strip().lower() in ("1", "true", "yes")
    key = (license_key or "").strip()
    if not db_url or not require_flag:
        return True, ""
    if not key:
        return False, "សូមបញ្ចូល License Key ដើម្បីប្រើប្រាស់"
    try:
        import urllib.request, json, time
        safe_key = urllib.parse.quote(key, safe="")
        url = f"{db_url}/licenses/{safe_key}.json"
        with urllib.request.urlopen(url, timeout=6) as resp:
            data = json.loads(resp.read().decode("utf-8") or "null")
        if not isinstance(data, dict):
            return False, "License Key មិនត្រឹមត្រូវ ឬរកមិនឃើញ"
        if data.get("disabled") is True or data.get("status") == "disabled":
            return False, "License Key ត្រូវបានផ្អាក"
        exp = data.get("expires_at")
        if exp is not None:
            try:
                if float(exp) < time.time():
                    return False, "License Key ផុតកំណត់សុពលភាពហើយ"
            except Exception:
                pass
        return True, ""
    except Exception as exc:
        return False, f"មិនអាចផ្ទៀងផ្ទាត់ License Key៖ {exc}"

def build_mobile_logo_vf(logo_mode: str, vid_w: int = 1280, vid_h: int = 720):
    w = max(64, int(vid_w or 1280))
    h = max(64, int(vid_h or 720))
    if logo_mode == "crop_tb":
        top_cut = max(2, int(h * 0.08))
        bot_cut = max(2, int(h * 0.11))
        ch = max(64, h - top_cut - bot_cut)
        return f"crop=iw:{ch}:0:{top_cut},scale=trunc(iw/2)*2:trunc(ih/2)*2"
    if logo_mode == "crop_bottom":
        ch = max(64, int(h * 0.88))
        return f"crop=iw:{ch}:0:0,scale=trunc(iw/2)*2:trunc(ih/2)*2"
    if logo_mode == "crop_top":
        top_cut = max(2, int(h * 0.10))
        ch = max(64, h - top_cut)
        return f"crop=iw:{ch}:0:{top_cut},scale=trunc(iw/2)*2:trunc(ih/2)*2"
    if logo_mode == "delogo_tr":
        lw = max(20, min(w - 10, int(w * 0.22)))
        lh = max(16, min(h - 10, int(h * 0.10)))
        lx = max(2, w - lw - max(8, int(w * 0.02)))
        ly = max(2, int(h * 0.02))
        return f"delogo=x={lx}:y={ly}:w={lw}:h={lh}:show=0"
    if logo_mode == "delogo_br":
        lw = max(20, min(w - 10, int(w * 0.24)))
        lh = max(16, min(h - 10, int(h * 0.11)))
        lx = max(2, w - lw - max(8, int(w * 0.02)))
        ly = max(2, h - lh - max(8, int(h * 0.02)))
        return f"delogo=x={lx}:y={ly}:w={lw}:h={lh}:show=0"
    return None

def probe_dims(path: Path):
    try:
        out = run_cmd([
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=width,height",
            "-of", "csv=p=0:s=x", str(path)
        ]).strip()
        if "x" in out:
            a, b = out.split("x", 1)
            return int(a), int(b)
    except Exception:
        pass
    return 1280, 720

def render_video_with_narration(video_path: Path, tts_items, out_mp4: Path, work: Path, speed_factor: float = 1.0, bg_mode: str = "mute", logo_mode: str = "none"):
    orig_dur = get_duration(video_path) or 10.0
    vid_speed = max(0.5, min(2.0, float(speed_factor or 1.0)))
    scaled_dur = orig_dur / vid_speed

    has_ts = any(item[1].get("start") is not None for item in tts_items)
    raw_mp3 = work / "narration_raw.mp3"

    if has_ts:
        parts = []
        cursor = 0.0
        for idx_i, (orig_idx, seg, clip_p) in enumerate(tts_items):
            st = seg.get("start")
            if st is None:
                st = cursor
            target_start = max(cursor, float(st) / vid_speed)
            gap = target_start - cursor
            if gap > 0.04:
                sil_p = work / f"sil_{idx_i:04d}.mp3"
                run_cmd([
                    "ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=24000:cl=mono",
                    "-t", f"{gap:.3f}", "-c:a", "libmp3lame", "-b:a", "128k", str(sil_p)
                ])
                parts.append(sil_p)
                cursor += gap
            parts.append(clip_p)
            cursor += (get_duration(clip_p) or 0.4)

        if scaled_dur > cursor + 0.15:
            tail_p = work / "sil_tail.mp3"
            run_cmd([
                "ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=24000:cl=mono",
                "-t", f"{scaled_dur - cursor:.3f}", "-c:a", "libmp3lame", "-b:a", "128k", str(tail_p)
            ])
            parts.append(tail_p)

        concat_txt = work / "concat.txt"
        concat_txt.write_text("".join(f"file \x27{str(p).replace(chr(92), chr(47))}\x27\n" for p in parts), encoding="utf-8")
        run_cmd(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_txt), "-c:a", "libmp3lame", "-b:a", "128k", str(raw_mp3)])
    else:
        concat_txt = work / "concat.txt"
        concat_txt.write_text("".join(f"file \x27{str(p).replace(chr(92), chr(47))}\x27\n" for _, _, p in tts_items), encoding="utf-8")
        run_cmd(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_txt), "-c:a", "libmp3lame", "-b:a", "128k", str(raw_mp3)])

    vw, vh = probe_dims(video_path)
    logo_vf = build_mobile_logo_vf(logo_mode, vw, vh)
    has_speed = abs(vid_speed - 1.0) > 1e-4
    need_v_reencode = bool(logo_vf) or has_speed
    cmd = ["ffmpeg", "-y", "-i", str(video_path), "-i", str(raw_mp3)]
    fc_parts = []
    v_map = "0:v:0"
    if need_v_reencode:
        v_chain = []
        if logo_vf:
            v_chain.append(logo_vf)
        if has_speed:
            v_chain.append(f"setpts=PTS/{vid_speed:.4f}")
        fc_parts.append(f"[0:v]{','.join(v_chain)}[v]")
        v_map = "[v]"

    if bg_mode in ("low", "soft"):
        vol_val = "0.12" if bg_mode == "low" else "0.25"
        if has_speed:
            at_str = build_atempo(vid_speed)
            fc_parts.append(f"[0:a]volume={vol_val},{at_str}[bg];[1:a]apad[fg];[bg][fg]amix=inputs=2:duration=first[a]")
        else:
            fc_parts.append(f"[0:a]volume={vol_val}[bg];[1:a]apad[fg];[bg][fg]amix=inputs=2:duration=first[a]")
        cmd.extend(["-filter_complex", ";".join(fc_parts), "-map", v_map, "-map", "[a]"])
    else:
        if need_v_reencode:
            fc_parts.append("[1:a]apad[a]")
            cmd.extend(["-filter_complex", ";".join(fc_parts), "-map", v_map, "-map", "[a]"])
        else:
            cmd.extend(["-map", v_map, "-map", "1:a:0", "-af", "apad"])

    if need_v_reencode:
        cmd.extend(["-c:v", "libx264", "-preset", "ultrafast", "-crf", "23", "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-c:a", "aac", "-b:a", "128k", "-shortest", str(out_mp4)])
    else:
        cmd.extend(["-c:v", "copy", "-movflags", "+faststart", "-c:a", "aac", "-b:a", "128k", "-shortest", str(out_mp4)])
    run_cmd(cmd)

HTML_PAGE = """<!DOCTYPE html>
<html lang="km">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no" />
  <title>KIRA RG AI · សម្រាយរឿង Mobile Studio</title>
  <style>
    :root {
      --bg: #130810;
      --card: #240f1d;
      --elev: #34152a;
      --input: #170912;
      --pink: #ec4899;
      --pink-bright: #f9a8d4;
      --emerald: #10b981;
      --cyan: #0ea5e9;
      --text: #fff1f7;
      --muted: #d196b4;
      --border: #7a1f4c;
    }
    * { box-sizing: border-box; -webkit-tap-highlight-color: transparent; }
    body {
      margin: 0;
      font-family: "Khmer OS Siemreap", system-ui, -apple-system, sans-serif;
      background: var(--bg);
      color: var(--text);
      padding-bottom: 36px;
    }
    .app-wrap {
      max-width: 540px;
      margin: 0 auto;
      padding: 12px;
    }
    .top-bar {
      background: var(--card);
      border: 1.5px solid var(--border);
      border-radius: 22px;
      padding: 14px 16px;
      display: flex;
      align-items: center;
      justify-content: space-between;
      margin-bottom: 12px;
    }
    .brand-title {
      font-size: 20px;
      font-weight: 800;
      color: var(--pink-bright);
    }
    .brand-sub {
      font-size: 11px;
      color: var(--muted);
    }
    .pill-badge {
      background: var(--elev);
      color: var(--pink-bright);
      border: 1px solid var(--pink);
      border-radius: 999px;
      padding: 4px 10px;
      font-size: 11px;
      font-weight: 700;
    }
    .card {
      background: var(--card);
      border: 1.5px solid var(--border);
      border-radius: 22px;
      padding: 14px;
      margin-bottom: 12px;
    }
    .sec-title {
      font-size: 14px;
      font-weight: 700;
      color: var(--pink-bright);
      margin-bottom: 8px;
    }
    label {
      display: block;
      font-size: 12px;
      color: var(--muted);
      margin: 8px 0 4px;
    }
    input[type="password"], input[type="text"], select, textarea {
      width: 100%;
      background: var(--input);
      color: var(--text);
      border: 1.5px solid var(--border);
      border-radius: 16px;
      padding: 11px 14px;
      font-size: 14px;
      font-family: inherit;
      outline: none;
    }
    input:focus, select:focus, textarea:focus {
      border-color: var(--pink);
    }
    textarea {
      min-height: 150px;
      resize: vertical;
      line-height: 1.65;
    }
    .file-box {
      background: var(--elev);
      border: 1.5px dashed var(--pink);
      border-radius: 18px;
      padding: 14px;
      text-align: center;
      font-size: 13px;
      color: var(--text);
    }
    .btn {
      width: 100%;
      border: none;
      border-radius: 999px;
      padding: 13px 16px;
      font-size: 14px;
      font-weight: 700;
      font-family: inherit;
      color: #fff;
      cursor: pointer;
      margin-top: 8px;
      transition: transform 0.1s ease, opacity 0.15s ease;
    }
    .btn:active { transform: scale(0.98); }
    .btn:disabled { opacity: 0.55; cursor: not-allowed; }
    .btn-primary { background: linear-gradient(135deg, #db2777, #ec4899); }
    .btn-emerald { background: linear-gradient(135deg, #059669, #10b981); }
    .btn-cyan { background: linear-gradient(135deg, #0284c7, #0ea5e9); }
    .row-2 {
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 8px;
    }
    .status-box {
      background: var(--elev);
      border-radius: 16px;
      padding: 10px 12px;
      font-size: 12px;
      color: var(--text);
      margin-top: 8px;
      line-height: 1.5;
    }
    video {
      width: 100%;
      border-radius: 18px;
      background: #000;
      margin-top: 8px;
      max-height: 320px;
    }
    .dl-link {
      display: block;
      text-align: center;
      text-decoration: none;
      margin-top: 8px;
    }
  </style>
</head>
<body>
  <div class="app-wrap">
    <div class="top-bar">
      <div>
        <div class="brand-title">💎 KIRA RG AI · សម្រាយរឿង</div>
        <div class="brand-sub">Mobile Studio · បកប្រែ & សំឡេងខ្មែរតាមតួអង្គ</div>
      </div>
      <div class="pill-badge">KIRA RG AI</div>
    </div>

    <div class="card">
      <div class="sec-title">① ជ្រើសរើសវីដេអូ & API Key</div>
      <label for="videoInput" class="file-box" id="fileLabel" style="cursor:pointer; display:block; margin:0;">
        📁 ចុចទីនេះដើម្បីជ្រើសរើសវីដេអូ (MP4, MKV, MOV)
      </label>
      <input
        type="file"
        id="videoInput"
        name="video"
        onchange="window.__pickVideo && window.__pickVideo(this)"
        style="width:100%; margin-top:8px; padding:10px; background:var(--elev); color:var(--text); border:1.5px solid var(--cyan); border-radius:16px; font-size:13px;"
      />

      <div id="pickedPreviewCard" style="display:none; margin-top:10px; background:var(--elev); border:1.5px solid var(--emerald); border-radius:18px; padding:10px;">
        <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:6px;">
          <span style="font-size:12px; font-weight:700; color:#6ee7b7;">🎬 វីដេអូដែលបានជ្រើសរើស (ចុច Play ដើម្បីពិនិត្យ)</span>
          <span id="pickedMetaBadge" style="font-size:11px; color:var(--pink-bright); background:var(--input); padding:2px 8px; border-radius:999px;"></span>
        </div>
        <video id="localSourcePreview" controls playsinline preload="metadata" style="display:block; width:100%; border-radius:14px; background:#000; max-height:240px; margin-top:4px;"></video>
        <div id="pickedFileInfo" style="font-size:12px; color:var(--text); margin-top:6px; word-break:break-all;"></div>
      </div>

      <label for="licenseKeyInput">License Key (បើមានកំណត់ Key លើ Server / Firebase)</label>
      <input type="text" id="licenseKeyInput" placeholder="ឧ. KIRA-7D-XXXX (ទុកទទេ បើមិនបង្ខំ Key)" />

      <label for="apiKeyInput">Gemini API Key (ទុកទទេ បើដាក់ក្នុង Server .env រួច)</label>
      <input type="password" id="apiKeyInput" placeholder="បិទភ្ជាប់ API Key បើចង់ប្រើផ្ទាល់..." />
    </div>

    <div class="card">
      <div class="sec-title">② កំណត់សំឡេង & ល្បឿន</div>
      <label for="voiceSelect">សំឡេងអ្នកអាន</label>
      <select id="voiceSelect">
        <option value="auto-dialogue">🎭 តួប្រុស & តួស្រី ស្វ័យប្រវត្តិ</option>
        <option value="story-dynamic">🎬 និទានរឿងសម្រាយ</option>
        <option value="km-KH-SreymomNeural">🌸 ស្រី - ស្រីមុំ ទន់ភ្លន់</option>
        <option value="sreymom-expressive">✨ ស្រី - ស្រីមុំ រស់រវើក</option>
        <option value="km-KH-PisethNeural">🎙️ ប្រុស - ពិសិដ្ឋ ធ្ងន់មាំ</option>
        <option value="piseth-energetic">⚡ ប្រុស - ពិសិដ្ឋ រហ័សរហួន</option>
      </select>

      <div class="row-2">
        <div>
          <label for="speedSelect">ល្បឿនវីដេអូ</label>
          <select id="speedSelect">
            <option value="0.85">0.85x</option>
            <option value="1.0" selected>1.0x</option>
            <option value="1.15">1.15x</option>
            <option value="1.25">1.25x</option>
            <option value="1.5">1.5x</option>
          </select>
        </div>
        <div>
          <label for="bgSelect">សំឡេងដើម</label>
          <select id="bgSelect">
            <option value="mute" selected>🔇 បិទសំឡេងដើម</option>
            <option value="low">🔉 ទាប (12%)</option>
            <option value="soft">🔈 តិច (25%)</option>
          </select>
        </div>
      </div>

      <label for="logoSelect">កាត់ / លុប Logo ជាប់វីដេអូ</label>
      <select id="logoSelect">
        <option value="none" selected>🚫 រក្សាវីដេអូដើម</option>
        <option value="crop_tb">✂️ កាត់ស៊ុមលើ & ក្រោម</option>
        <option value="crop_bottom">✂️ កាត់ផ្នែកខាងក្រោម (12%)</option>
        <option value="crop_top">✂️ កាត់ផ្នែកខាងលើ (10%)</option>
        <option value="delogo_tr">🧽 លុប Logo ជ្រុងស្ដាំខាងលើ</option>
        <option value="delogo_br">🧽 លុប Logo ជ្រុងស្ដាំខាងក្រោម</option>
      </select>

      <button class="btn btn-primary" id="runBtn" type="button">✦ បកប្រែ និងបង្កើតវីដេអូ</button>
      <div class="status-box" id="statusBox">⏳ រង់ចាំជ្រើសរើសវីដេអូ...</div>
    </div>

    <div class="card">
      <div class="sec-title">③ មើលវីដេអូ & កែអត្ថបទខ្មែរ</div>
      <video id="previewPlayer" controls playsinline style="display:none"></video>
      <a id="downloadBtn" class="btn btn-emerald dl-link" style="display:none" download="samray_khmer.mp4">💾 ទាញយកវីដេអូ MP4</a>
      <button class="btn btn-cyan" id="downloadSrtBtn" type="button" style="display:none">📄 ទាញយកអក្សររត់ (.srt)</button>

      <label for="scriptArea">អត្ថបទបកប្រែភាសាខ្មែរ</label>
      <textarea id="scriptArea" placeholder="អត្ថបទបកប្រែនឹងបង្ហាញនៅទីនេះ..."></textarea>
      <button class="btn btn-cyan" id="rebuildBtn" type="button">🔊 បង្កើតសំឡេងពីអត្ថបទនេះ</button>
    </div>
  </div>

  <script>
    const videoInput = document.getElementById("videoInput");
    const fileLabel = document.getElementById("fileLabel");
    const statusBox = document.getElementById("statusBox");
    const scriptArea = document.getElementById("scriptArea");
    const previewPlayer = document.getElementById("previewPlayer");
    const downloadBtn = document.getElementById("downloadBtn");
    const runBtn = document.getElementById("runBtn");
    const rebuildBtn = document.getElementById("rebuildBtn");

    let selectedFile = null;



    let selectedFileName = "video.mp4";
    let localPreviewUrl = null;

    function fmtDur(sec) {
      if (!sec || !isFinite(sec)) return "";
      const m = Math.floor(sec / 60);
      const s = Math.floor(sec % 60);
      return `${m}:${s < 10 ? "0" : ""}${s}`;
    }

    function bindVideoFile(f) {
      if (!f) return;
      selectedFile = f;
      selectedFileName = f.name || "video.mp4";
      const mb = (f.size / (1024 * 1024)).toFixed(1);

      fileLabel.textContent = `✅ បានភ្ជាប់វីដេអូ: ${selectedFileName} (${mb} MB)`;
      fileLabel.style.borderColor = "#10b981";
      statusBox.textContent = `✅ វីដេអូ "${selectedFileName}" (${mb} MB) បានចូលរួចរាល់! សូមពិនិត្យវីដេអូខាងលើ រួចចុច 'បកប្រែ និងបង្កើតវីដេអូ'។`;

      const card = document.getElementById("pickedPreviewCard");
      const localVid = document.getElementById("localSourcePreview");
      const infoEl = document.getElementById("pickedFileInfo");
      const badgeEl = document.getElementById("pickedMetaBadge");

      if (card) card.style.display = "block";
      if (infoEl) infoEl.textContent = `📄 ឈ្មោះ៖ ${selectedFileName} · ទំហំ៖ ${mb} MB`;
      if (badgeEl) badgeEl.textContent = `${mb} MB`;

      try {
        if (localPreviewUrl) {
          URL.revokeObjectURL(localPreviewUrl);
        }
        localPreviewUrl = URL.createObjectURL(f);
        if (localVid) {
          localVid.onloadedmetadata = function() {
            const dStr = fmtDur(localVid.duration);
            const resStr = (localVid.videoWidth && localVid.videoHeight)
              ? `${localVid.videoWidth}x${localVid.videoHeight}`
              : "";
            const parts = [dStr ? `⏱️ ${dStr}` : "", resStr ? `📐 ${resStr}` : "", `${mb} MB`].filter(Boolean);
            if (badgeEl) badgeEl.textContent = parts.join(" · ");
          };
          localVid.src = localPreviewUrl;
          localVid.load();
        }
      } catch (e) {
        if (infoEl) infoEl.textContent += " (ត្រៀមរួចរាល់សម្រាប់បកប្រែ)";
      }
    }

    window.__pickVideo = function(el) {
      const f = (el && el.files && el.files[0]) || null;
      if (!f) {
        statusBox.textContent = "⚠️ មិនទាន់ទទួលបានឯកសារទេ សូមចុចប៊ូតុង Choose File ខាងលើម្ដងទៀត។";
        return;
      }
      bindVideoFile(f);
    };

    let lastSeenFileRef = null;
    function syncVideoInputNow() {
      const f = (videoInput && videoInput.files && videoInput.files[0]) || null;
      if (f && f !== lastSeenFileRef) {
        lastSeenFileRef = f;
        bindVideoFile(f);
      }
      return f;
    }

    videoInput.addEventListener("change", function() { syncVideoInputNow(); window.__pickVideo(this); });
    videoInput.addEventListener("input", function() { syncVideoInputNow(); window.__pickVideo(this); });
    window.addEventListener("focus", function() { setTimeout(syncVideoInputNow, 150); });
    document.addEventListener("visibilitychange", function() {
      if (!document.hidden) setTimeout(syncVideoInputNow, 150);
    });
    setInterval(syncVideoInputNow, 400);

    function postFormWithProgress(url, formData, onProgress) {
      return new Promise((resolve, reject) => {
        const xhr = new XMLHttpRequest();
        xhr.open("POST", url, true);
        xhr.upload.onprogress = function(ev) {
          if (ev.lengthComputable && typeof onProgress === "function") {
            const pct = Math.min(100, Math.round((ev.loaded / ev.total) * 100));
            onProgress(pct);
          }
        };
        xhr.onload = function() {
          let data = {};
          try { data = JSON.parse(xhr.responseText || "{}"); } catch (e) {}
          if (xhr.status >= 200 && xhr.status < 300) {
            resolve(data);
          } else {
            reject(new Error(data.error || ("Server Error " + xhr.status)));
          }
        };
        xhr.onerror = function() {
          reject(new Error("ការផ្ទុកវីដេអូទៅ Server ត្រូវបានកាត់ផ្ដាច់ (សូមពិនិត្យអ៊ីនធឺណិត ឬទំហំវីដេអូ)"));
        };
        xhr.send(formData);
      });
    }

    function setBusy(b) {
      runBtn.disabled = b;
      rebuildBtn.disabled = b;
    }

    runBtn.addEventListener("click", async () => {
      const f = syncVideoInputNow() || selectedFile || (videoInput.files && videoInput.files[0]);
      if (!f) {
        statusBox.textContent = "⚠️ សូមចុច Choose File ដើម្បីជ្រើសរើសវីដេអូជាមុនសិន។";
        return;
      }
      if (!selectedFile) {
        bindVideoFile(f);
      }
      setBusy(true);
      statusBox.textContent = "📤 កំពុងផ្ទុកវីដេអូឡើង Server (0%)...";
      try {
        const fd = new FormData();
        fd.append("video", f, f.name || selectedFileName);
        fd.append("api_key", document.getElementById("apiKeyInput").value.trim());
        fd.append("voice_id", document.getElementById("voiceSelect").value);
        fd.append("speed", document.getElementById("speedSelect").value);
        fd.append("bg_mode", document.getElementById("bgSelect").value);
        fd.append("logo_mode", document.getElementById("logoSelect").value);
        fd.append("license_key", document.getElementById("licenseKeyInput").value.trim());

        const data = await postFormWithProgress("/api/process", fd, (pct) => {
          if (pct < 100) {
            statusBox.textContent = `📤 កំពុងផ្ទុកវីដេអូឡើង Server (${pct}%)...`;
          } else {
            statusBox.textContent = "⚡ ផ្ទុកចប់ 100%! កំពុងបកប្រែខ្មែរ និងបង្កើតសំឡេង AI...";
          }
        });

        scriptArea.value = data.script || "";
        window.__lastSrt = data.srt || "";
        previewPlayer.src = data.video_url;
        previewPlayer.style.display = "block";
        downloadBtn.href = data.video_url;
        downloadBtn.style.display = "block";
        const srtBtn = document.getElementById("downloadSrtBtn");
        if (window.__lastSrt) {
          srtBtn.style.display = "block";
        }
        const stList = Array.isArray(data.steps) ? data.steps.join(" → ") : "";
        statusBox.textContent = "✅ បង្កើតវីដេអូសំឡេងខ្មែររួចរាល់!" + (stList ? "\n" + stList : "");
      } catch (err) {
        statusBox.textContent = "❌ " + err.message;
      } finally {
        setBusy(false);
      }
    });

    rebuildBtn.addEventListener("click", async () => {
      const f = syncVideoInputNow() || selectedFile || (videoInput.files && videoInput.files[0]);
      if (!f) {
        statusBox.textContent = "⚠️ សូមជ្រើសរើសវីដេអូជាមុនសិន។";
        return;
      }
      if (!selectedFile) {
        bindVideoFile(f);
      }
      const txt = scriptArea.value.trim();
      if (!txt) {
        statusBox.textContent = "⚠️ មិនមានអត្ថបទសម្រាប់បង្កើតសំឡេងទេ។";
        return;
      }
      setBusy(true);
      statusBox.textContent = "🔊 កំពុងផ្ទុក និងបង្កើតសំឡេងខ្មែរឡើងវិញ (0%)...";
      try {
        const fd = new FormData();
        fd.append("video", f, f.name || selectedFileName);
        fd.append("script", txt);
        fd.append("voice_id", document.getElementById("voiceSelect").value);
        fd.append("speed", document.getElementById("speedSelect").value);
        fd.append("bg_mode", document.getElementById("bgSelect").value);
        fd.append("logo_mode", document.getElementById("logoSelect").value);

        const data = await postFormWithProgress("/api/rebuild", fd, (pct) => {
          if (pct < 100) {
            statusBox.textContent = `📤 កំពុងបញ្ជូនវីដេអូ (${pct}%)...`;
          } else {
            statusBox.textContent = "🔊 កំពុងផ្គុំសំឡេងខ្មែរថ្មីជាមួយវីដេអូ...";
          }
        });

        previewPlayer.src = data.video_url;
        previewPlayer.style.display = "block";
        downloadBtn.href = data.video_url;
        downloadBtn.style.display = "block";
        statusBox.textContent = "✅ បង្កើតសំឡេងថ្មីរួចរាល់!";
      } catch (err) {
        statusBox.textContent = "❌ " + err.message;
      } finally {
        setBusy(false);
      }
    });

    document.getElementById("downloadSrtBtn").addEventListener("click", () => {
      if (!window.__lastSrt) return;
      const blob = new Blob([window.__lastSrt], { type: "text/plain;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "kira_rg_ai_khmer.srt";
      a.click();
      URL.revokeObjectURL(url);
    });

  </script>
</body>
</html>
"""


@app.get("/health")
async def health_check():
    return {"status": "ok", "service": "samrayreung-mobile"}

@app.get("/", response_class=HTMLResponse)
async def home():
    return HTML_PAGE

@app.post("/api/process")
async def api_process(
    video: UploadFile = File(...),
    api_key: str = Form(""),
    voice_id: str = Form("auto-dialogue"),
    speed: float = Form(1.0),
    bg_mode: str = Form("mute"),
    logo_mode: str = Form("none"),
    license_key: str = Form(""),
):
    if genai is None:
        return JSONResponse(status_code=500, content={"error": "Missing google-genai library"})
    ok_lic, lic_err = check_optional_license(license_key)
    if not ok_lic:
        return JSONResponse(status_code=403, content={"error": lic_err})
    key = (api_key or os.getenv("GEMINI_API_KEY", "")).strip()
    if not key or len(key) < 10:
        return JSONResponse(status_code=400, content={"error": "សូមបញ្ចូល Gemini API Key ក្នុង .env ឬប្រអប់ API Key"})

    job_id = uuid.uuid4().hex[:10]
    work = WORK_ROOT / job_id
    work.mkdir(parents=True, exist_ok=True)
    try:
        in_vid = work / f"input_{Path(video.filename or 'video.mp4').name}"
        in_vid.write_bytes(await video.read())

        audio_mp3 = work / "source.mp3"
        run_cmd(["ffmpeg", "-y", "-i", str(in_vid), "-vn", "-ac", "1", "-ar", "16000", "-b:a", "32k", str(audio_mp3)])

        chunk_sec = 42.0
        chunks_dir = work / "chunks"
        chunks_dir.mkdir()
        run_cmd([
            "ffmpeg", "-y", "-i", str(audio_mp3),
            "-f", "segment", "-segment_time", str(int(chunk_sec)),
            "-reset_timestamps", "1", "-c", "copy",
            str(chunks_dir / "part_%03d.mp3")
        ])
        parts = sorted(chunks_dir.glob("part_*.mp3"))
        if not parts:
            return JSONResponse(status_code=400, content={"error": "វីដេអូមិនមានសំឡេងសម្រាប់បកប្រែទេ"})

        client = genai.Client(api_key=key)
        models = discover_models(client)
        prompt = (
            "អ្នកជាអ្នកបកប្រែរឿងខ្លីជាភាសាខ្មែរ។ "
            "កំណត់ម៉ោង [MM:SS.ms - MM:SS.ms] [M/F] អត្ថបទខ្មែរ ឱ្យចំពេលនិយាយ។ "
            "ឆ្លើយតែបន្ទាត់ពេលវេលា និងអត្ថបទបកប្រែប៉ុណ្ណោះ។"
        )

        all_timed = []
        for idx, p_file in enumerate(parts):
            resp = None
            for m_name in models:
                try:
                    resp = client.models.generate_content(
                        model=m_name,
                        contents=[types.Part.from_bytes(data=p_file.read_bytes(), mime_type="audio/mp3"), prompt],
                        config=types.GenerateContentConfig(temperature=0.2),
                    )
                    break
                except Exception:
                    continue
            if resp and resp.text:
                all_timed.extend(parse_timed_lines(resp.text.strip(), offset_sec=idx * chunk_sec))

        script_clean = clean_khmer_script("\n\n".join(x["text"] for x in all_timed if x.get("text")))
        if not script_clean:
            return JSONResponse(status_code=400, content={"error": "មិនទទួលបានអត្ថបទបកប្រែពី Gemini"})

        tts_items = await synth_segments(all_timed, voice_id, work)
        if not tts_items:
            return JSONResponse(status_code=500, content={"error": "មិនអាចបង្កើតសំឡេង TTS បានទេ"})

        out_mp4 = work / "output_khmer.mp4"
        render_video_with_narration(in_vid, tts_items, out_mp4, work, speed_factor=speed, bg_mode=bg_mode, logo_mode=logo_mode)

        srt_text = build_srt_from_timed(all_timed)
        return {"script": script_clean, "srt": srt_text, "video_url": f"/api/video/{job_id}", "steps": ["ដកស្រង់សំឡេង", "បកប្រែខ្មែរ", "បង្កើតសំឡេង AI", "ផ្គុំវីដេអូ MP4"]}
    except Exception as exc:
        return JSONResponse(status_code=500, content={"error": str(exc)})

@app.post("/api/rebuild")
async def api_rebuild(
    video: UploadFile = File(...),
    script: str = Form(...),
    voice_id: str = Form("auto-dialogue"),
    speed: float = Form(1.0),
    bg_mode: str = Form("mute"),
    logo_mode: str = Form("none"),
):
    job_id = uuid.uuid4().hex[:10]
    work = WORK_ROOT / job_id
    work.mkdir(parents=True, exist_ok=True)
    try:
        in_vid = work / f"input_{Path(video.filename or 'video.mp4').name}"
        in_vid.write_bytes(await video.read())
        lines = [clean_line(x) for x in script.split("\n") if clean_line(x)]
        segs = [{"text": ln, "start": None, "end": None, "gender": None} for ln in lines]
        tts_items = await synth_segments(segs, voice_id, work)
        if not tts_items:
            return JSONResponse(status_code=500, content={"error": "មិនអាចបង្កើតសំឡេង TTS បានទេ"})
        out_mp4 = work / "output_khmer.mp4"
        render_video_with_narration(in_vid, tts_items, out_mp4, work, speed_factor=speed, bg_mode=bg_mode, logo_mode=logo_mode)
        return {"video_url": f"/api/video/{job_id}"}
    except Exception as exc:
        return JSONResponse(status_code=500, content={"error": str(exc)})

@app.get("/api/video/{job_id}")
async def get_video(job_id: str):
    if not re.fullmatch(r"[a-f0-9]{10}", job_id):
        raise HTTPException(status_code=400, detail="Invalid job id")
    out_mp4 = WORK_ROOT / job_id / "output_khmer.mp4"
    if not out_mp4.exists():
        raise HTTPException(status_code=404, detail="Video not found")
    return FileResponse(path=str(out_mp4), media_type="video/mp4", filename="samray_khmer.mp4")

if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("PORT", "8000"))
    uvicorn.run("server:app", host="0.0.0.0", port=port, reload=False)
