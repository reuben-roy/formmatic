"""Record a real-time side-by-side comparison video (baseline vs formmatic) from a held-out run.

    bench/.venv/bin/python bench/harness/record_video.py --harness claude --model haiku --form hospital_preadmission --patient SYN-00006 --heldout --out-dir heldout-v1
"""
from __future__ import annotations

import argparse
import html
import json
import subprocess
import sys
import tempfile
from pathlib import Path

from playwright.sync_api import sync_playwright

HERE = Path(__file__).resolve().parent
BENCH = HERE.parent
sys.path.insert(0, str(HERE))
from agents_report import cost as calc_cost  # noqa: E402


def _render_banner(out_png: Path, text: str, bg: str, width: int = 640, height: int = 40) -> None:
    """Render a crisp banner PNG via headless Chromium (avoids needing ffmpeg libfreetype/drawtext)."""
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": width, "height": height})
        page.set_content(
            f"""<!doctype html><style>
            html,body{{margin:0;width:{width}px;height:{height}px;background:{bg};color:#f9fafb;
            font:600 15px/1 -apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;
            display:flex;align-items:center;padding:0 14px;box-sizing:border-box;}}
            </style><body>{html.escape(text)}</body>"""
        )
        page.screenshot(path=str(out_png))
        browser.close()


def _frames_to_mp4(frames_dir: Path, out_mp4: Path, total_seconds: float, label: str, done_badge: str, accent: str) -> None:
    frames = sorted(list(frames_dir.glob("*.png")) + list(frames_dir.glob("*.jpg")))
    if not frames:
        raise RuntimeError(f"no frames captured in {frames_dir}")
    times = [int(f.stem.split("_")[1]) / 1000.0 for f in frames]
    concat = frames_dir / "frames.txt"
    lines = []
    for i, frame in enumerate(frames):
        dur = (times[i + 1] - times[i]) if i + 1 < len(frames) else max(2.0, total_seconds - times[i] + 2.0)
        dur = max(0.05, dur)
        lines.append(f"file '{frame.resolve()}'")
        lines.append(f"duration {dur:.3f}")
    lines.append(f"file '{frames[-1].resolve()}'")
    concat.write_text("\n".join(lines) + "\n")

    header_png = frames_dir / "header.png"
    badge_png = frames_dir / "badge.png"
    _render_banner(header_png, label, "#111827", width=640, height=40)
    _render_banner(badge_png, done_badge, accent, width=640, height=42)

    finish_t = times[-1]
    fc = (
        "[0:v]scale=640:500:force_original_aspect_ratio=decrease:force_divisible_by=2:eval=frame,"
        "pad=640:540:(ow-iw)/2:40:color=0x111827:eval=frame,format=yuv420p[base];"
        "[1:v]format=yuv420p[hdr];"
        "[2:v]format=yuv420p[bdg];"
        "[base][hdr]overlay=0:0:eof_action=repeat[with_hdr];"
        f"[with_hdr][bdg]overlay=0:498:eof_action=repeat:enable='gte(t,{finish_t:.2f})'[out]"
    )
    proc = subprocess.run(
        ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat),
         "-i", str(header_png), "-i", str(badge_png),
         "-filter_complex", fc, "-map", "[out]",
         "-r", "15", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out_mp4)],
        capture_output=True, text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed ({proc.returncode}):\n{proc.stderr[-2500:]}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--harness", default="claude")
    ap.add_argument("--model", default="haiku")
    ap.add_argument("--form", default="hospital_preadmission")
    ap.add_argument("--patient", default="SYN-00006")
    ap.add_argument("--heldout", action="store_true")
    ap.add_argument("--out-dir", default="heldout-v1")
    ap.add_argument("--out", help="output mp4 path (default: bench/results/<out-dir>/comparison_<form>.mp4)")
    args = ap.parse_args()

    out_dir = BENCH / "results" / args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    out_mp4 = Path(args.out) if args.out else out_dir / f"comparison_{args.harness}_{args.model.replace('/', '_')}_{args.form}.mp4"

    with tempfile.TemporaryDirectory(prefix="fm-video-") as tmp:
        tmp_path = Path(tmp)
        rows = {}
        frame_dirs = {}
        for arm in ("baseline", "formmatic"):
            fdir = tmp_path / arm
            frame_dirs[arm] = fdir
            cmd = [
                sys.executable, str(HERE / "agents.py"),
                "--harness", args.harness, "--model", args.model, "--arm", arm,
                "--form", args.form, "--patient", args.patient, "--out-dir", args.out_dir,
                "--record-frames", str(fdir),
            ]
            if args.heldout:
                cmd.append("--heldout")
            print(f"Running {arm} on {args.form} ({args.patient})...", flush=True)
            res = subprocess.run(cmd, capture_output=True, text=True)
            tag = f"{args.harness}.{args.model.replace('/', '_')}.{arm}.{args.form}.{args.patient}.r1"
            row_path = out_dir / f"{tag}.json"
            if res.returncode != 0 or not row_path.exists():
                raise SystemExit(f"{arm} run failed: {(res.stderr or res.stdout)[-400:]}")
            rows[arm] = json.loads(row_path.read_text())
            print(f"  {arm}: {rows[arm]['correct']}/{rows[arm]['fields']} in {rows[arm]['seconds']}s", flush=True)

        total_s = max(rows["baseline"]["seconds"], rows["formmatic"]["seconds"])
        clips = {}
        for arm in ("baseline", "formmatic"):
            r = rows[arm]
            usd, _ = calc_cost(r)
            cost_txt = f"${usd:.4f} API" if usd is not None else "local $0"
            title = f"{'Baseline (Playwright MCP)' if arm == 'baseline' else 'Formmatic MCP'}  ·  {args.harness}/{args.model}"
            badge = f"DONE in {r['seconds']}s  ·  {cost_txt}  ·  {r['correct']}/{r['fields']} correct"
            accent = "#374151" if arm == "baseline" else "#065f46"
            clip = tmp_path / f"{arm}.mp4"
            _frames_to_mp4(frame_dirs[arm], clip, total_s, title, badge, accent)
            clips[arm] = clip

        subprocess.run(
            ["ffmpeg", "-y", "-i", str(clips["baseline"]), "-i", str(clips["formmatic"]),
             "-filter_complex", "[0:v][1:v]hstack=inputs=2[v]", "-map", "[v]",
             "-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out_mp4)],
            check=True, capture_output=True, text=True,
        )
        print(f"Wrote comparison video: {out_mp4}", flush=True)


if __name__ == "__main__":
    main()
