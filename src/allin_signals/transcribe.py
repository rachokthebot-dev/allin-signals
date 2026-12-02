"""Audio -> Whisper words -> pyannote speaker turns -> speaker-labelled segments."""
import json
import subprocess
import urllib.request

from .config import AUDIO, TRANSCRIPTS

WHISPER_MODEL = "mlx-community/whisper-large-v3-turbo"
DIARIZE_MODEL = "pyannote/speaker-diarization-community-1"
# Spelling hint so Whisper gets the hosts' names right.
NAMES_HINT = ("All-In podcast with Jason Calacanis, Chamath Palihapitiya, David Sacks "
              "and David Friedberg. Besties, J-Cal, Sacks, Freeberg.")


def slug(ep) -> str:
    return f"{ep['published']}_{ep['id'][-8:]}"


def paths(ep):
    s = slug(ep)
    return AUDIO / f"{s}.m4a", TRANSCRIPTS / f"{s}.whisper.json", TRANSCRIPTS / f"{s}.diar.json"


def download(ep):
    """Fetch the MP3 and keep a 16 kHz mono copy (~5x smaller) until diarization is done."""
    audio, _, _ = paths(ep)
    if audio.exists():
        return audio
    AUDIO.mkdir(parents=True, exist_ok=True)
    tmp = audio.with_suffix(".mp3")
    req = urllib.request.Request(ep["audio_url"], headers={"User-Agent": "podcast-client"})
    with urllib.request.urlopen(req, timeout=600) as r, open(tmp, "wb") as f:
        while chunk := r.read(1 << 20):
            f.write(chunk)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", tmp, "-vn", "-ac", "1", "-ar", "16000",
                    "-c:a", "aac", "-b:a", "32k", audio], check=True)
    tmp.unlink()
    return audio


def whisper(ep):
    audio, out, _ = paths(ep)
    if out.exists():
        return out
    import mlx_whisper
    r = mlx_whisper.transcribe(str(audio), path_or_hf_repo=WHISPER_MODEL, language="en",
                               word_timestamps=True, initial_prompt=NAMES_HINT,
                               condition_on_previous_text=False)
    words = [{"s": round(w["start"], 2), "e": round(w["end"], 2), "w": w["word"]}
             for seg in r["segments"] for w in seg.get("words", [])]
    TRANSCRIPTS.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(words))
    return out


_pipeline = None


def diarize(ep):
    audio, _, out = paths(ep)
    if out.exists():
        return out
    global _pipeline
    if _pipeline is None:
        import torch
        from huggingface_hub import get_token
        from pyannote.audio import Pipeline
        _pipeline = Pipeline.from_pretrained(DIARIZE_MODEL, token=get_token())
        _pipeline.to(torch.device("mps"))
    wav = audio.with_suffix(".wav")       # pyannote reads wav reliably
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", audio, wav], check=True)
    try:
        res = _pipeline(str(wav))
    finally:
        wav.unlink()
    ann = getattr(res, "exclusive_speaker_diarization", res)
    turns = [{"s": round(t.start, 2), "e": round(t.end, 2), "spk": spk}
             for t, _, spk in ann.itertracks(yield_label=True)]
    out.write_text(json.dumps(turns))
    return out


def merge(words: list[dict], turns: list[dict], max_gap: float = 1.5) -> list[dict]:
    """Give each word the speaker whose turn overlaps it most, then group runs into segments."""
    segs, j = [], 0
    for w in words:
        while j < len(turns) and turns[j]["e"] < w["s"]:
            j += 1
        best, best_ov = None, 0.0
        for t in turns[max(j - 1, 0): j + 3]:
            ov = min(w["e"], t["e"]) - max(w["s"], t["s"])
            if ov > best_ov:
                best, best_ov = t["spk"], ov
        spk = best or (segs[-1]["speaker"] if segs else "UNKNOWN")
        if segs and segs[-1]["speaker"] == spk and w["s"] - segs[-1]["end"] <= max_gap:
            segs[-1]["end"] = w["e"]
            segs[-1]["text"] += w["w"]
        else:
            segs.append({"start": w["s"], "end": w["e"], "speaker": spk, "text": w["w"]})
    for s in segs:
        s["text"] = s["text"].strip()
    return [s for s in segs if s["text"]]


def store(con, ep):
    audio, wpath, dpath = paths(ep)
    segs = merge(json.loads(wpath.read_text()), json.loads(dpath.read_text()))
    con.execute("DELETE FROM segments WHERE episode_id=?", (ep["id"],))
    con.executemany("INSERT INTO segments (episode_id,start,end,speaker,text) VALUES (?,?,?,?,?)",
                    [(ep["id"], s["start"], s["end"], s["speaker"], s["text"]) for s in segs])
    con.execute("UPDATE episodes SET status='transcribed' WHERE id=?", (ep["id"],))
    con.commit()
    audio.unlink(missing_ok=True)         # both passes done; free the disk
    return len(segs)


def run(con, ep, diarize_ok: bool = True) -> str:
    download(ep)
    whisper(ep)
    if not diarize_ok:
        return "whispered"
    diarize(ep)
    store(con, ep)
    return "transcribed"
