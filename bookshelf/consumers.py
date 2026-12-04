"""Audio reader WebSocket consumer.

Protocol (authoritative spec, Section 9): each ``segment_meta`` text frame is
immediately followed by exactly one binary audio frame for that segment.

For TTS *documents* the server synthesizes/streams audio. For *native
audiobooks* the client plays the file URLs directly over HTTP; the consumer
only sends metadata and persists progress.
"""

from __future__ import annotations

import asyncio
import json
import logging

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncWebsocketConsumer
from django.conf import settings

from .models import AUDIOBOOK, Book, ReaderSettings, ReadingProgress
from .services import NoReadableFile

logger = logging.getLogger(__name__)

PROGRESS_SAVE_EVERY = 5     # persist every N segments
LOOKAHEAD = 2               # segments to stay ahead of paced playback


class ReaderConsumer(AsyncWebsocketConsumer):
    async def connect(self):
        # Book primary keys are UUIDs; keep the raw string (int() raised here).
        self.book_id = self.scope["url_route"]["kwargs"]["book_id"]
        self.user = self.scope.get("user")
        self.play_task: asyncio.Task | None = None
        self.position = 0
        # True only once narration has actually moved the playhead. Without this
        # guard every disconnect re-saved the position read at connect time, and
        # silently overwrote progress the REST endpoint saved while the reader
        # was just reading (page view / scrolling) -- reverting to an old spot.
        self.moved = False
        self.voice = getattr(settings, "TTS_DEFAULT_VOICE", "en-US-Neural2-F")
        self.language = getattr(settings, "TTS_DEFAULT_LANGUAGE", "en-US")
        self.segments: list[dict] = []
        self.toc: list[dict] = []
        # Automatic reader: cast each line to a voice that matches the
        # speaker's gender and mood. Off by default; the caster is built once
        # per session because it carries the book's character->voice cast.
        self.auto_voice = False
        self.caster = None
        self.caster_built = False

        # Listening requires an account: narration costs real TTS spend, and
        # progress/bookmarks are per-user. Reading a public book without an
        # account is served by the REST endpoints, not this socket.
        if not self.user or not self.user.is_authenticated:
            await self.close(code=4401)
            return

        self.book = await self._load_book()
        if self.book is None:
            await self.close(code=4404)
            return

        settings_obj = await self._load_settings()
        if settings_obj:
            self.voice = settings_obj["voice_name"] or self.voice
            self.language = settings_obj["language_code"] or self.language
            self.auto_voice = settings_obj["auto_voice"]

        resume = await self._load_progress()
        self.position = resume["segment_index"]

        await self.accept()

        if self.book.book_type == AUDIOBOOK:
            await self._send_json({
                "type": "ready",
                "book_type": "audiobook",
                "tracks": await self._load_tracks(),
                "toc": await self._load_audio_chapters(),
                "resume": resume,
            })
            return

        # A book whose upload failed has no file to parse. Close with a clear
        # reason instead of letting the exception escape the consumer.
        if not await self._load_structure():
            await self._send_json({
                "type": "error",
                "code": "no_readable_file",
                "detail": "This book has no uploaded file yet. Re-upload it from the book page.",
            })
            await self.close(code=4404)
            return

        await self._send_json({
            "type": "ready",
            "book_type": "document",
            "total_segments": len(self.segments),
            "toc": self.toc,
            "voice": self.voice,
            "auto_voice": self.auto_voice,
            # The client greys out the toggle when the book was parsed before
            # narration labelling existed, or has no dialogue worth casting.
            "auto_voice_available": await self._auto_voice_available(),
            "resume": resume,
        })

    async def disconnect(self, code):
        await self._cancel_play()
        if self.moved:
            await self._save_progress(self.position)

    async def receive(self, text_data=None, bytes_data=None):
        if not text_data:
            return
        try:
            msg = json.loads(text_data)
        except json.JSONDecodeError:
            await self._error("bad_request", "Invalid JSON.")
            return
        action = msg.get("action")
        handler = getattr(self, f"_action_{action}", None)
        if handler is None:
            await self._error("bad_request", f"Unknown action: {action}")
            return
        await handler(msg)

    # -- actions ---------------------------------------------------------
    async def _action_play(self, msg):
        if "voice" in msg and msg["voice"]:
            self.voice = msg["voice"]
        target = msg.get("segment_index", self.position)
        await self._start_stream(target)

    async def _action_resume(self, msg):
        await self._start_stream(self.position)

    async def _action_pause(self, msg):
        await self._cancel_play()
        if self.moved:
            await self._save_progress(self.position)
        await self._send_json({"type": "paused", "segment_index": self.position})

    async def _action_stop(self, msg):
        await self._cancel_play()
        if self.moved:
            await self._save_progress(self.position)
        await self._send_json({"type": "stopped", "segment_index": self.position})

    async def _action_seek(self, msg):
        target = int(msg.get("segment_index", self.position))
        await self._start_stream(target)

    async def _action_set_voice(self, msg):
        self.voice = msg.get("voice") or self.voice
        # The cast is derived from the narrator voice (same model and locale),
        # so changing narrator invalidates it.
        self.caster = None
        self.caster_built = False
        # Re-synthesize upcoming segments with the new voice (past stays cached).
        await self._send_json({"type": "voice_changed", "voice": self.voice})
        if self.play_task and not self.play_task.done():
            await self._start_stream(self.position)

    async def _action_set_auto_voice(self, msg):
        self.auto_voice = bool(msg.get("enabled"))
        await self._persist_auto_voice(self.auto_voice)
        await self._send_json({
            "type": "auto_voice_changed", "enabled": self.auto_voice,
        })
        # Take effect now rather than at the next chapter: the reader just
        # asked for a different performance of what they are listening to.
        if self.play_task and not self.play_task.done():
            await self._start_stream(self.position)

    async def _action_set_speed(self, msg):
        # Speed is applied client-side via playbackRate; ack only.
        await self._send_json({"type": "speed_ack", "speed": msg.get("speed", 1.0)})

    async def _action_next_chapter(self, msg):
        target = self._chapter_start(self._current_chapter() + 1)
        if target is not None:
            await self._start_stream(target)

    async def _action_prev_chapter(self, msg):
        target = self._chapter_start(self._current_chapter() - 1)
        if target is not None:
            await self._start_stream(target)

    async def _action_save_progress(self, msg):
        # Used by the native-audiobook client to checkpoint its HTML5 position.
        self.position = int(msg.get("segment_index", self.position))
        await self._save_progress(
            self.position,
            audio_ms=int(msg.get("audio_ms", 0)),
            chapter_index=int(msg.get("chapter_index", self._current_chapter())),
        )
        await self._send_json({"type": "progress_saved", "segment_index": self.position})

    # -- streaming loop --------------------------------------------------
    async def _start_stream(self, start_index: int):
        await self._cancel_play()
        start_index = max(0, min(start_index, max(0, len(self.segments) - 1)))
        self.position = start_index
        self.moved = True
        self.play_task = asyncio.create_task(self._stream_from(start_index))

    async def _cancel_play(self):
        if self.play_task and not self.play_task.done():
            self.play_task.cancel()
            try:
                await self.play_task
            except asyncio.CancelledError:
                pass
        self.play_task = None

    async def _stream_from(self, start_index: int):
        try:
            if self.auto_voice and not self.caster_built:
                # Built once per session: it reads the provider catalogue
                # (cached) and then holds this book's character -> voice cast,
                # so every later segment costs a dict lookup. The flag also
                # stops a provider outage being retried on every seek.
                self.caster_built = True
                self.caster = await self._build_caster()

            prev_duration = 0.0
            for offset, index in enumerate(range(start_index, len(self.segments))):
                seg = self.segments[index]
                voice = self._voice_for(seg)
                meta = None
                # One unsynthesizable paragraph must not end the book. Retry
                # once (failures are often transient -- a dropped gRPC stream
                # or a rate limit), then skip it and keep going. Previously
                # this returned, so playback stopped dead at the bad segment.
                for attempt in (1, 2):
                    try:
                        meta = await self._synthesize(seg["text"], voice)
                        break
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        logger.warning(
                            "synthesis attempt %s/2 failed for segment %s",
                            attempt, index, exc_info=(attempt == 2),
                        )
                        if attempt == 1:
                            await asyncio.sleep(0.5)

                if meta is None:
                    # Non-fatal: tell the client which segment was dropped so it
                    # can surface a hint, then continue with the next one.
                    await self._send_json({
                        "type": "segment_skipped",
                        "segment_index": index,
                        "reason": "synthesis_failed",
                    })
                    self.position = index
                    continue

                narration = seg.get("narration")
                await self._send_json({
                    "type": "segment_meta",
                    "segment_index": index,
                    "chapter_index": seg.get("chapter_index", 0),
                    "page": seg.get("page"),
                    "text": seg["text"],
                    "kind": seg.get("kind", "paragraph"),
                    "duration_ms": meta["duration_ms"],
                    # So the player can show who is speaking and in what mood.
                    "voice": voice,
                    "speaker": (narration or {}).get("speaker") or "",
                    "tone": (narration or {}).get("tone") or "neutral",
                })
                await self.send(bytes_data=meta["audio"])

                self.position = index
                if index % PROGRESS_SAVE_EVERY == 0:
                    await self._save_progress(index)
                    await self._send_json({"type": "progress_saved", "segment_index": index})

                # Pace so we stay ~LOOKAHEAD segments ahead, never flooding.
                if offset >= LOOKAHEAD and prev_duration > 0:
                    await asyncio.sleep(prev_duration)
                prev_duration = meta["duration_ms"] / 1000.0
            await self._save_progress(self.position)
            await self._send_json({"type": "ended", "segment_index": self.position})
        except asyncio.CancelledError:
            raise

    @database_sync_to_async
    def _synthesize(self, text, voice=None):
        from .tts import synthesize_segment
        return synthesize_segment(text, voice or self.voice, self.language)

    # -- automatic voice casting -----------------------------------------
    def _voice_for(self, segment: dict) -> str:
        """Which voice reads this paragraph."""
        if not self.auto_voice or self.caster is None:
            return self.voice
        return self.caster.voice_for(segment.get("narration"))

    @database_sync_to_async
    def _build_caster(self):
        from .tts.casting import VoiceCaster

        try:
            caster = VoiceCaster(self.voice, language=self.language)
        except Exception:
            logger.exception("could not build the voice cast; using one voice")
            return None
        if not caster.available:
            logger.info("voice catalogue empty; auto-casting unavailable")
            return None
        return caster

    @database_sync_to_async
    def _auto_voice_available(self) -> bool:
        """True when this book carries narration labels worth casting."""
        return any(s.get("narration") for s in self.segments)

    @database_sync_to_async
    def _persist_auto_voice(self, enabled: bool) -> None:
        ReaderSettings.objects.update_or_create(
            user=self.user, defaults={"auto_voice": enabled}
        )

    # -- chapter helpers -------------------------------------------------
    def _current_chapter(self) -> int:
        if not self.segments:
            return 0
        idx = min(self.position, len(self.segments) - 1)
        return self.segments[idx].get("chapter_index", 0)

    def _chapter_start(self, chapter_index: int):
        if chapter_index < 0 or chapter_index >= len(self.toc):
            return None
        return self.toc[chapter_index].get("start_segment", 0)

    # -- data loading (sync ORM in executor) -----------------------------
    @database_sync_to_async
    def _load_book(self):
        book = Book.objects.filter(pk=self.book_id).first()
        if not book:
            return None
        if book.status == "public" or book.user_id == self.user.id:
            return book
        return None

    @database_sync_to_async
    def _load_settings(self):
        s = ReaderSettings.objects.filter(user=self.user).first()
        if not s:
            return None
        return {
            "voice_name": s.voice_name,
            "language_code": s.language_code,
            "auto_voice": s.auto_voice,
        }

    @database_sync_to_async
    def _load_progress(self):
        p = ReadingProgress.objects.filter(user=self.user, book_id=self.book_id).first()
        if not p:
            return {"segment_index": 0, "char_offset": 0, "chapter_index": 0, "audio_ms": 0}
        return {
            "segment_index": p.segment_index,
            "char_offset": p.char_offset,
            "chapter_index": p.chapter_index,
            "audio_ms": p.audio_ms,
        }

    def _load_structure_sync(self):
        from . import services
        book_file = self.book.primary_file()
        structure = services.get_or_build_structure(book_file)
        return structure.segments, structure.toc

    async def _load_structure(self) -> bool:
        """Populate segments/toc. Returns False when the book has no file."""
        try:
            self.segments, self.toc = await database_sync_to_async(
                self._load_structure_sync
            )()
            return True
        except NoReadableFile:
            logger.warning("book %s has no readable file", self.book_id)
            return False

    @database_sync_to_async
    def _load_tracks(self):
        tracks = []
        for f in self.book.files.order_by("order", "id"):
            try:
                url = f.file.url
            except Exception:
                url = None
            tracks.append({
                "id": f.id, "order": f.order, "title": f.track_title,
                "url": url, "duration_ms": f.duration_ms, "fmt": f.fmt,
            })
        return tracks

    @database_sync_to_async
    def _load_audio_chapters(self):
        return [
            {
                "index": c.index, "title": c.title, "start_ms": c.start_ms,
                "end_ms": c.end_ms, "book_file": c.book_file_id,
            }
            for c in self.book.audio_chapters.all()
        ]

    @database_sync_to_async
    def _save_progress(self, segment_index, audio_ms=0, chapter_index=None):
        total = max(1, self.book.total_segments or len(self.segments) or 1)
        seg = None
        if 0 <= segment_index < len(self.segments):
            seg = self.segments[segment_index]
        ReadingProgress.objects.update_or_create(
            user=self.user, book_id=self.book_id,
            defaults={
                "segment_index": segment_index,
                "chapter_index": chapter_index if chapter_index is not None
                else (seg.get("chapter_index", 0) if seg else 0),
                "page": seg.get("page") if seg else None,
                "percent": round(min(1.0, segment_index / total) * 100, 2),
                "audio_ms": audio_ms,
                # Narration moved the playhead, so any page-view locator is stale.
                "locator": {},
            },
        )

    # -- io helpers ------------------------------------------------------
    async def _send_json(self, payload):
        await self.send(text_data=json.dumps(payload))

    async def _error(self, code, detail=""):
        await self._send_json({"type": "error", "code": code, "detail": detail})
