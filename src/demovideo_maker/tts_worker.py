"""Isolated edge-tts worker executed in the managed tool Python environment."""

import asyncio
import json
from pathlib import Path
import sys


async def _list_voices(locale_prefix):
    import edge_tts

    raw = await edge_tts.list_voices()
    prefix = (locale_prefix or "").strip().lower()
    voices = []
    for entry in raw:
        locale = entry.get("Locale", "")
        if prefix and not locale.lower().startswith(prefix):
            continue
        voices.append({
            "short_name": entry.get("ShortName", ""),
            "name": entry.get("Name", ""),
            "locale": locale,
            "gender": entry.get("Gender", ""),
            "friendly_name": entry.get("FriendlyName", ""),
            "status": entry.get("Status", ""),
            "voice_tag": entry.get("VoiceTag", {}),
        })
    voices.sort(key=lambda item: (item["locale"], item["short_name"]))
    return voices


async def _synthesize(items):
    import edge_tts

    results = []
    for item in items:
        output_path = Path(item["output_path"])
        output_path.parent.mkdir(parents=True, exist_ok=True)
        communicate = edge_tts.Communicate(
            text=item["text"],
            voice=item["voice"],
            rate=item.get("rate", "+0%"),
            pitch=item.get("pitch", "+0Hz"),
            volume=item.get("volume", "+0%"),
        )
        await communicate.save(str(output_path))
        results.append({
            "index": item["index"],
            "output_path": str(output_path),
            "size_bytes": output_path.stat().st_size if output_path.is_file() else 0,
        })
    return results


def main():
    if len(sys.argv) < 3:
        raise SystemExit("Usage: tts_worker.py <voices|synthesize> ...")
    mode = sys.argv[1]
    if mode == "voices":
        output_path = Path(sys.argv[2])
        locale_prefix = sys.argv[3] if len(sys.argv) > 3 else ""
        voices = asyncio.run(_list_voices(locale_prefix))
        output_path.write_text(json.dumps({"voices": voices}, ensure_ascii=False, indent=2), encoding="utf-8")
        return
    if mode == "synthesize":
        if len(sys.argv) < 4:
            raise SystemExit("Usage: tts_worker.py synthesize <request.json> <response.json>")
        request_path = Path(sys.argv[2])
        response_path = Path(sys.argv[3])
        payload = json.loads(request_path.read_text(encoding="utf-8"))
        results = asyncio.run(_synthesize(payload.get("items", [])))
        response_path.write_text(json.dumps({"items": results}, ensure_ascii=False, indent=2), encoding="utf-8")
        return
    raise SystemExit(f"Unknown tts_worker mode: {mode}")


if __name__ == "__main__":
    main()
