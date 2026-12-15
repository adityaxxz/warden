// Turns the frames recorded by demo-gif.spec.ts into demo.mp4 (sharp, for sharing) and demo.gif
// (README, about 8 MB: flat UI colours need no dithering). Usage: node e2e/demo-gif.build.mjs <GIF_DIR> [gif width] [gif fps]
import { execFileSync } from "node:child_process";
import { readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";

const [dir, width = "880", fps = "8"] = process.argv.slice(2);
if (!dir) throw new Error("usage: node e2e/demo-gif.build.mjs <GIF_DIR> [gif width] [gif fps]");
const framesDir = join(dir, "frames");
const { frames, end } = JSON.parse(readFileSync(join(framesDir, "frames.json"), "utf8"));

// Chrome sends a frame only when something changed: each one lasts until the next.
const lines = [];
frames.forEach((f, i) => {
  const next = i + 1 < frames.length ? frames[i + 1].t : end;
  lines.push(`file '${f.file}'`, `duration ${Math.max(0.001, next - f.t).toFixed(4)}`);
});
lines.push(`file '${frames.at(-1).file}'`); // the concat demuxer drops the last duration otherwise
writeFileSync(join(framesDir, "list.txt"), lines.join("\n") + "\n");

const ff = (...args) => execFileSync("ffmpeg", ["-loglevel", "error", "-y", ...args], { stdio: "inherit" });
const mp4 = join(dir, "demo.mp4");
ff("-f", "concat", "-safe", "0", "-i", join(framesDir, "list.txt"),
  "-vf", "fps=30,scale=1600:-2:flags=lanczos", "-c:v", "libx264", "-preset", "slow", "-crf", "16",
  "-pix_fmt", "yuv420p", "-movflags", "+faststart", mp4);
const v = `fps=${fps},scale=${width}:-1:flags=lanczos`;
const pal = join(dir, "pal.png");
ff("-i", mp4, "-vf", `${v},palettegen=max_colors=128:stats_mode=diff`, pal);
ff("-i", mp4, "-i", pal, "-lavfi", `${v}[x];[x][1:v]paletteuse=dither=none:diff_mode=rectangle`, join(dir, "demo.gif"));
console.log(`wrote ${mp4} and ${join(dir, "demo.gif")}`);
