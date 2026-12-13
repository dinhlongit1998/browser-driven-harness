# Download a Facebook Reel as MP4 (tải video Reels)

Use for a user-supplied `https://www.facebook.com/reel/<numeric-id>` link, including locale or tracking parameters. Save the requested Reel locally, not to Facebook's Saved collection. Use Browser Harness directly for this read-only workflow. Requires `ffmpeg`, `ffprobe` and `curl`.

## Identify the requested video

Set `BH_TELEMETRY=0` before launching `browser-harness`. Open the URL with `new_tab(url)` and keep the returned target ID. Check the final Facebook host and `/reel/<id>` path. Stop for login, MFA, consent, inaccessible content or a different Reel. Never export cookies or log signed media URLs.

A background tab may show several `<video>` elements with zero dimensions or blob URLs. Do not use the first video, scroll the feed or force playback. Read only the requested ID's DASH manifest from the page's JSON. In the harness, with `url` set to the supplied link:

```python
import json, re, time
from urllib.parse import urlsplit

reel_id = re.fullmatch(r'/reel/([0-9]+)/?', urlsplit(url).path)[1]
lookup = r'''(id => {
  if (!['www.facebook.com', 'facebook.com', 'm.facebook.com'].includes(location.hostname) ||
      location.pathname.replace(/\/$/, '') !== '/reel/' + id) return null;
  function find(node) {
    if (!node || typeof node !== 'object') return;
    if (node.id === id) {
      const result = node.videoDeliveryResponseFragment?.videoDeliveryResponseResult;
      const xml = result?.dash_manifests?.[0]?.manifest_xml;
      if (xml) return xml;
    }
    for (const child of Object.values(node)) {
      const xml = find(child);
      if (xml) return xml;
    }
  }
  for (const script of document.querySelectorAll('script[type="application/json"]')) {
    if (!script.textContent.includes(id)) continue;
    const xml = find(JSON.parse(script.textContent));
    if (xml) return xml;
  }
  return null;
})(''' + json.dumps(reel_id) + ')'
for _ in range(20):
    xml = js(lookup)
    if xml:
        break
    time.sleep(0.5)
if not xml:
    raise RuntimeError('No matching Reel manifest; inspect access and page state')
```

## Download and verify

- Parse `xml` locally with `xml.etree.ElementTree.fromstring`. For each `.//{*}AdaptationSet`, inspect its `{*}Representation` children. Read `mimeType` from the representation or inherit it from the set. Use only clear, single-period streams with complete file `{*}BaseURL` entries. Stop for DRM, segmented-only media or ambiguous tracks.
- Choose the video with greatest pixel area, breaking ties by numeric `bandwidth`, and the highest-bandwidth audio on the same timeline. Keep the original codecs and speed. If audio is absent, verify whether the source is silent before reporting success.
- Use a private temporary directory. Validate each HTTPS URL's hostname ends in `.fbcdn.net`. Fetch promptly with `curl -fsS -o <file> <url>` using an argument array, not shell interpolation. Do not share the manifest or signed links. Stop on access errors.
- Mux to a new temporary MP4: `ffmpeg -nostdin -n -v error -i video -i audio -map 0:v:0 -map 1:a:0 -c copy -movflags +faststart reel.mp4`. Do not re-encode unless requested.
- Check `ffprobe -v error -show_entries stream=codec_name,width,height,duration:format=size -of compact reel.mp4` against the chosen tracks and MPD `mediaPresentationDuration` (allow frame rounding). Decode with `ffmpeg -v error -xerror -i reel.mp4 -map 0:v -map 0:a -f null -`. Only publish a verified file. Default to `Facebook-Reel-<id>.mp4` in the user's Downloads directory; never overwrite an existing file.
- Remove temporary files and close only the owned tab with `cdp('Target.closeTarget', targetId=tab_id)` in `finally`. Report the absolute file path, resolution, duration and audio status.

## Analyze a Reel with rea-video (phân tích, bóc tách, cách dựng)

For download-only requests, stop after verification. When the user asks how a Reel was made, whether it is AI, or how to recreate the editing, load `skill://rea-video` and pass the verified local MP4, never the Facebook page or signed URLs. Reuse the already verified download for the same ID. Keep analysis outside the checkout in a fresh directory beside the MP4.

- For a quick visual check, use `rea-video tiles "$mp4" --start "$start" --end "$end" --every 0.5 -o "$dir/check.jpg"` within the clip's duration. Inspect the frames in order; sample more densely around fast changes. This is not a full breakdown.
- For a breakdown, run `rea-video memory`, then `rea-video decompose "$mp4" -o "$dir" --lang en` for Vietnamese requests. Do not upload media to an external VLM by default. Check `rea-video summary "$dir/breakdown.json"` for the actual VLM status.
- Run `rea-video review "$dir"`. Inspect the storyboard, audio chart and shot sheets; complete `review_answers.json` only for reviewed shots, then run `rea-video apply-review "$dir" --by "$reviewer"` with the actual reviewer name. Recheck the summary and link the resulting `report.html`. Answer in the user's language.
- Distinguish frame observations from inferred camera motion, audio events and AI provenance. Facebook transcoding can erase metadata. Agent frame review does not mean the CLI sent video or audio to a model.
