import os
import re
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import streamlit as st
from faster_whisper import WhisperModel

APP_NAME = "My Free Clip"

st.set_page_config(page_title=APP_NAME, page_icon="🎬", layout="wide")

st.markdown("""
<style>
.block-container {max-width: 1050px; padding-top: 1.4rem;}
.hero {padding: 22px; border-radius: 18px; background: linear-gradient(120deg,#171c35,#343b70); color:white;}
.small {opacity:.78; font-size:.9rem;}
.clipbox {padding:14px; border:1px solid #5555; border-radius:14px; margin:10px 0;}
</style>
""", unsafe_allow_html=True)

st.markdown('<div class="hero"><h1>🎬 My Free Clip</h1><p>Long videos ko short clips mein badlein — subtitles, captions aur hashtags ke saath.</p><p class="small">Free starter version • AI-assisted highlights • MP4 export</p></div>', unsafe_allow_html=True)

st.info("Privacy: Video is processed in this app session. Is starter app mein video ko permanently store karne ka feature nahi hai. Sirf woh videos upload karein jinhein use karne ka haq aapke paas ho.")

@st.cache_resource(show_spinner=False)
def load_model():
    # Tiny model is chosen to reduce memory use on free hosting.
    return WhisperModel("tiny", device="cpu", compute_type="int8")

def run_cmd(args):
    p = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if p.returncode != 0:
        raise RuntimeError(p.stderr[-2500:] or "Video processing failed.")
    return p.stdout

def srt_time(seconds):
    ms = int(max(0, seconds) * 1000)
    h, rem = divmod(ms, 3600000)
    m, rem = divmod(rem, 60000)
    s, ms = divmod(rem, 1000)
    return f"{h:02}:{m:02}:{s:02},{ms:03}"

def clean_text(text):
    return re.sub(r"\s+", " ", text).strip()

HOOK_WORDS = {
    "secret", "mistake", "shocking", "surprising", "never", "always", "best",
    "worst", "why", "how", "truth", "important", "amazing", "incredible",
    "secret", "lesson", "warning", "problem", "solution", "because"
}
def score_text(text, duration):
    t = text.lower()
    words = re.findall(r"\b[\w']+\b", t)
    if not words:
        return 0
    score = 35
    if "?" in text:
        score += 12
    if "!" in text:
        score += 6
    score += min(24, sum(1 for w in words if w in HOOK_WORDS) * 5)
    # Prefer a useful amount of speech, not just a few words.
    density = len(words) / max(duration, 1)
    if 1.5 <= density <= 4.0:
        score += 15
    elif density > 4.0:
        score += 8
    score += min(8, len(words) // 12)
    return min(95, score)

def make_candidates(segments, clip_len, total_duration):
    # Create overlapping windows, then rank by transcript-based engagement signals.
    starts = []
    step = max(8, clip_len // 2)
    pos = 0
    while pos + 5 < total_duration:
        starts.append(float(pos))
        pos += step
    candidates = []
    for start in starts:
        end = min(total_duration, start + clip_len)
        if end - start < min(8, clip_len):
            continue
        chosen = [s for s in segments if s["end"] > start and s["start"] < end]
        text = clean_text(" ".join(s["text"] for s in chosen))
        if len(text.split()) < 8:
            continue
        score = score_text(text, end-start)
        candidates.append({"start": start, "end": end, "text": text, "score": score})
    candidates.sort(key=lambda x: x["score"], reverse=True)
    # Avoid returning near-identical windows.
    selected = []
    for c in candidates:
        if all(abs(c["start"] - s["start"]) > clip_len * 0.55 for s in selected):
            selected.append(c)
        if len(selected) >= 6:
            break
    return selected

def write_srt(segments, start, end, path):
    lines = []
    idx = 1
    for seg in segments:
        if seg["end"] <= start or seg["start"] >= end:
            continue
        a = max(0, seg["start"] - start)
        b = min(end, seg["end"]) - start
        txt = clean_text(seg["text"])
        if not txt:
            continue
        lines.extend([str(idx), f"{srt_time(a)} --> {srt_time(max(a+0.15,b))}", txt, ""])
        idx += 1
    Path(path).write_text("\n".join(lines), encoding="utf-8")

def export_clip(video_path, candidate, segments, output_path, srt_path, burn):
    start, end = candidate["start"], candidate["end"]
    write_srt(segments, start, end, srt_path)
    # Center-crop to vertical 9:16. This is a simple crop, not AI face tracking.
    vf = "scale=1080:1920:force_original_aspect_ratio=decrease,pad=1080:1920:(ow-iw)/2:(oh-ih)/2:color=black"
    if burn:
        escaped = str(Path(srt_path).resolve()).replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")
        vf += f",subtitles='{escaped}':force_style='FontName=Arial,FontSize=18,Outline=2,Shadow=1,Alignment=2,MarginV=100'"
    args = [
        "ffmpeg", "-y", "-ss", str(start), "-i", str(video_path),
        "-t", str(end-start), "-vf", vf,
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "24",
        "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart",
        str(output_path)
    ]
    run_cmd(args)

def hashtags(text):
    words = re.findall(r"[A-Za-z0-9]+", text.lower())
    stop = {"this","that","with","from","your","have","what","when","then","they","them","will","would","could","should","about","there","their","because","into","just","very","like","know","also","only","video"}
    counts = {}
    for w in words:
        if len(w) >= 4 and w not in stop:
            counts[w] = counts.get(w, 0) + 1
    top = sorted(counts, key=counts.get, reverse=True)[:5]
    tags = ["#Shorts", "#Reels", "#ViralVideo"]
    tags += ["#" + re.sub(r"[^A-Za-z0-9]", "", w.title()) for w in top]
    return " ".join(tags[:8])

def make_caption(text):
    t = clean_text(text)
    first = re.split(r"(?<=[.!?])\s+", t)[0]
    if len(first) > 100:
        first = first[:97].rsplit(" ", 1)[0] + "..."
    if not first:
        first = "Watch this interesting moment!"
    return first + " 👀"

col1, col2 = st.columns([1.3, 1])
with col1:
    uploaded = st.file_uploader("Apni long video upload karein", type=["mp4","mov","mkv","webm"])
with col2:
    clip_len = st.select_slider("Clip ki length", options=[15, 20, 30, 45, 60], value=30)
    max_clips = st.selectbox("Kitni clips banani hain?", [2, 3, 4, 5, 6], index=2)
    burn = st.toggle("Subtitles video par lagayein", value=True)

if uploaded:
    st.video(uploaded)
    st.caption(f"File: {uploaded.name} • {uploaded.size/1024/1024:.1f} MB")
    if uploaded.size > 180 * 1024 * 1024:
        st.warning("Free hosting ke liye 180 MB se chhoti file use karna behtar hai. Default uploader limit 200 MB hai.")
    if st.button("✨ Find viral moments & create clips", type="primary", use_container_width=True):
        workdir = Path(tempfile.mkdtemp(prefix="myfreeclip_"))
        video_path = workdir / ("input" + Path(uploaded.name).suffix.lower())
        video_path.write_bytes(uploaded.getbuffer())
        try:
            with st.spinner("Video ki duration check ho rahi hai..."):
                info = json.loads(run_cmd(["ffprobe","-v","quiet","-print_format","json","-show_format",str(video_path)]))
                duration = float(info["format"]["duration"])
            if duration < 10:
                st.error("Video bohat chhoti hai. Kam az kam 10 seconds ki video upload karein.")
                st.stop()
            with st.spinner("Whisper AI audio sun kar transcript bana raha hai. Pehli dafa model load hone mein waqt lag sakta hai..."):
                model = load_model()
                whisper_segments, meta = model.transcribe(str(video_path), beam_size=1, vad_filter=True)
                segments = [{"start": float(s.start), "end": float(s.end), "text": s.text.strip()} for s in whisper_segments]
            if not segments:
                st.error("Audio/transcript nahi mila. Audio wali video upload karein.")
                st.stop()
            candidates = make_candidates(segments, int(clip_len), duration)[:max_clips]
            if not candidates:
                st.error("Useful speech moments nahi milay. Doosri video try karein.")
                st.stop()
            st.success(f"{len(candidates)} possible highlights mil gaye. Scores transcript signals par based hain, viral hone ki guarantee nahi.")
            for i, c in enumerate(candidates, 1):
                out = workdir / f"my_free_clip_{i}.mp4"
                srt = workdir / f"my_free_clip_{i}.srt"
                with st.spinner(f"Clip {i}/{len(candidates)} edit ho rahi hai..."):
                    export_clip(video_path, c, segments, out, srt, burn)
                st.markdown(f'<div class="clipbox"><b>Clip {i}</b> · Potential score: {c["score"]}/100 · {int(c["start"])}s–{int(c["end"])}s</div>', unsafe_allow_html=True)
                st.video(str(out))
                caption = make_caption(c["text"])
                tags = hashtags(c["text"])
                st.text_area("Suggested caption", caption, key=f"cap{i}")
                st.text_area("Suggested hashtags", tags, key=f"tag{i}")
                st.download_button(f"⬇️ Download clip {i} (MP4)", out.read_bytes(), file_name=out.name, mime="video/mp4", key=f"dl{i}", use_container_width=True)
                st.download_button(f"Download subtitles {i} (SRT)", srt.read_bytes(), file_name=srt.name, mime="application/x-subrip", key=f"srt{i}")
                with st.expander("Clip mein kya kaha gaya?"):
                    st.write(c["text"])
            st.caption("Tip: Har clip ko khud dekh kar check karein. Score sirf transcript ke hooks, questions, speech density aur keywords ka estimate hai.")
        except FileNotFoundError:
            st.error("FFmpeg/FFprobe nahi mila. Deployment files mein packages.txt zaroor add karein.")
        except Exception as e:
            st.error(f"Processing error: {e}")
        finally:
            # Streamlit download buttons read files during the current rerun/session.
            pass
else:
    st.markdown("### Shuru kaise karein?")
    st.write("1. MP4/MOV video choose karein. 2. Clip length set karein. 3. Find viral moments dabayein. 4. MP4 download karein.")
    st.caption("Starter build: English aur kai multilingual audios par Whisper transcript de sakta hai, lekin language/accent ke mutabiq accuracy badal sakti hai. Auto face-following, advanced transitions aur music mixing abhi included nahi.")
