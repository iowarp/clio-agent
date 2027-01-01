# The home page's plugins clip

`plugins-loop.edit.json` cuts `public/media/home/plugins-loop.mp4` (19.7 s, silent) from the
published film `plugins-scan-viewer.mp4`. Typing and the model's work are played five times
faster than in the film; the pointer's gestures keep the film's speed. Cut it again when the
film is replaced, from `site/video`:

```sh
node render-ffmpeg.mjs edits/home-plugins/plugins-loop.edit.json out/plugins-loop.mp4
ffmpeg -i out/plugins-loop.mp4 -an -c:v libx264 -crf 24 -preset slow -pix_fmt yuv420p \
  -movflags +faststart ../public/media/home/plugins-loop.mp4
ffmpeg -ss 15.6 -i ../public/media/home/plugins-loop.mp4 -frames:v 1 -c:v libwebp -quality 82 \
  ../public/media/home/plugins-loop.webp
```
