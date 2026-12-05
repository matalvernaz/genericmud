"""Native pygame audio backend: pan/gain math, channel mapping, real-mixer smoke."""

from __future__ import annotations

import struct
import wave

import pytest

from genericmud.sound.bus import SoundBus
from genericmud.sound.pygame_backend import (
    PygameSoundBackend,
    make_pygame_backend,
    stereo_volume,
)
from tests.helpers import RecordingDiag


class _FakeChannel:
    def __init__(self, index: int) -> None:
        self.index = index
        self.played: list[tuple] = []
        self.volume: tuple | None = None
        self.stopped = 0
        # Mirrors pygame.Channel.get_busy; tests flip it to simulate a finished cue.
        self.busy = True

    def play(self, sound, loops, fade_ms=0):
        self.played.append((sound, loops) if not fade_ms else (sound, loops, fade_ms))

    def fadeout(self, milliseconds):
        self.faded_out = milliseconds

    def set_volume(self, *volume):
        self.volume = volume

    def stop(self):
        self.stopped += 1

    def get_busy(self):
        return self.busy


class _FakeMusic:
    def __init__(self) -> None:
        self.loaded = None
        self.volume = None
        self.played: list[int] = []
        self.stopped = 0

    def load(self, file):
        self.loaded = file

    def set_volume(self, volume):
        self.volume = volume

    def play(self, loops):
        self.played.append(loops)

    def stop(self):
        self.stopped += 1


class _FakeMixer:
    def __init__(self, num: int = 8) -> None:
        self._num = num
        self.music = _FakeMusic()
        self._channels: dict[int, _FakeChannel] = {}

    def get_num_channels(self):
        return self._num

    def Channel(self, index):  # noqa: N802 - mirrors pygame.mixer.Channel
        return self._channels.setdefault(index, _FakeChannel(index))

    def Sound(self, path):  # noqa: N802 - mirrors pygame.mixer.Sound
        return ("sound", path)


def test_stereo_volume_center_left_right():
    assert stereo_volume(1.0, 0.0) == (1.0, 1.0)
    assert stereo_volume(1.0, -1.0) == (1.0, 0.0)  # full left
    assert stereo_volume(1.0, 1.0) == (0.0, 1.0)  # full right
    assert stereo_volume(0.5, 0.0) == (0.5, 0.5)


def test_stereo_volume_clamps_gain_and_pan():
    assert stereo_volume(2.0, 0.0) == (1.0, 1.0)  # gain clamps to 1
    assert stereo_volume(1.0, 5.0) == (0.0, 1.0)  # pan clamps to +1


def test_play_applies_loop_flag_and_stereo_volume():
    backend = PygameSoundBackend(_FakeMixer())
    backend.play("/abs/hit.wav", "sound", 0.5, -1.0, loop=True)
    channel = backend._channels["sound"]
    assert channel.played == [(("sound", "/abs/hit.wav"), -1)]  # loop -> loops=-1
    assert channel.volume == (0.5, 0.0)  # gain 0.5, panned hard left


def test_distinct_categories_get_distinct_channels():
    backend = PygameSoundBackend(_FakeMixer())
    backend.play("a.wav", "sound", 1.0, 0.0, False)
    backend.play("b.wav", "ambient", 1.0, 0.0, False)
    assert backend._channels["sound"].index != backend._channels["ambient"].index


def test_looping_cue_is_not_stolen_by_a_flood_of_one_shots():
    # The MUSHclient audio shim mints a fresh category per cue; with only a few physical
    # channels, a stream of one-shot footsteps must never land on (and cut) the looping music.
    # The old monotonic `index % num_channels` allocator wrapped and replayed a footstep on the
    # music's channel; here the music channel must receive exactly its one looping play, ever.
    mixer = _FakeMixer(num=3)
    backend = PygameSoundBackend(mixer)
    backend.play("area25.ogg", "music-cue", 0.2, 0.0, loop=True)  # loops -> stays busy forever
    music_channel = backend._channels["music-cue"]
    for i in range(20):
        cat = f"sfx-{i}"
        backend.play(f"{i}.wav", cat, 1.0, 0.0, loop=False)
        backend._channels[cat].busy = False  # that one-shot finished before the next fires
    # The looping music was never displaced: its physical channel only ever got its own cue.
    assert music_channel.played == [(("sound", "area25.ogg"), -1)]
    assert music_channel.stopped == 0
    # Finished one-shots were reclaimed, so the maps stayed bounded (not 21 stale entries).
    assert len(backend._channels) <= mixer.get_num_channels()


def test_same_category_reuses_its_channel_while_playing():
    # A re-fire on the same logical channel replaces on the SAME physical channel (native packs
    # rely on this: a new footstep on "steps" cuts the previous one).
    backend = PygameSoundBackend(_FakeMixer())
    backend.play("a.wav", "steps", 1.0, 0.0, False)
    first = backend._channels["steps"]
    backend.play("b.wav", "steps", 1.0, 0.0, False)  # still busy -> same channel object
    assert backend._channels["steps"] is first
    assert first.played == [(("sound", "a.wav"), 0), (("sound", "b.wav"), 0)]


def test_decoded_sounds_are_cached():
    backend = PygameSoundBackend(_FakeMixer())
    backend.play("same.wav", "sound", 1.0, 0.0, False)
    backend.play("same.wav", "sound", 1.0, 0.0, False)
    assert len(backend._sounds) == 1


def test_music_loads_sets_volume_and_loops():
    mixer = _FakeMixer()
    PygameSoundBackend(mixer).music("/abs/theme.ogg", "music", 0.4)
    assert mixer.music.loaded == "/abs/theme.ogg"
    assert mixer.music.volume == 0.4
    assert mixer.music.played == [-1]


def test_stop_routes_music_vs_sound_channel():
    mixer = _FakeMixer()
    backend = PygameSoundBackend(mixer)
    backend.play("a.wav", "sound", 1.0, 0.0, False)
    backend.stop("music")  # music stops even with no sound channel for it
    assert mixer.music.stopped == 1
    backend.stop("sound")
    assert backend._channels["sound"].stopped == 1


def test_missing_sound_warns_once_per_path():
    mixer = _FakeMixer()

    def boom(_path):
        raise RuntimeError("undecodable")

    mixer.Sound = boom  # every cue fails to decode
    messages: list[str] = []
    backend = PygameSoundBackend(mixer, on_error=messages.append)
    backend.play("/abs/miss.wav", "sound", 1.0, 0.0, False)
    backend.play("/abs/miss.wav", "sound", 1.0, 0.0, False)  # same path: no repeat warning
    backend.play("/abs/other.wav", "sound", 1.0, 0.0, False)
    assert len(messages) == 2
    assert "/abs/miss.wav" in messages[0]
    assert "/abs/other.wav" in messages[1]


def test_missing_sound_without_on_error_is_silent():
    mixer = _FakeMixer()

    def boom(_path):
        raise RuntimeError("undecodable")

    mixer.Sound = boom
    PygameSoundBackend(mixer).play("/abs/miss.wav", "sound", 1.0, 0.0, False)  # must not raise


def test_music_failure_warns():
    mixer = _FakeMixer()

    def boom(_path):
        raise RuntimeError("bad music")

    mixer.music.load = boom
    messages: list[str] = []
    PygameSoundBackend(mixer, on_error=messages.append).music("/abs/theme.ogg", "music", 0.5)
    assert len(messages) == 1 and "/abs/theme.ogg" in messages[0]


def test_diag_traces_backend_play_results():
    diag = RecordingDiag()
    PygameSoundBackend(_FakeMixer(), diag=diag).play("/abs/hit.wav", "sound", 0.5, 0.0, False)
    assert diag.fields("backend.play")["result"] == "OK"

    skip_mixer = _FakeMixer()

    def boom(_path):
        raise RuntimeError("undecodable")

    skip_mixer.Sound = boom
    skip_diag = RecordingDiag()
    PygameSoundBackend(skip_mixer, diag=skip_diag).play("/abs/miss.wav", "sound", 1.0, 0.0, False)
    assert skip_diag.fields("backend.play")["result"] == "SKIP"


def test_diag_traces_a_stop_with_the_file_and_channel_it_stopped():
    diag = RecordingDiag()
    backend = PygameSoundBackend(_FakeMixer(), diag=diag)
    backend.play("/abs/rain.wav", "ambient", 1.0, 0.0, True)
    backend.stop("ambient")
    assert diag.fields("backend.stop") == {"file": "/abs/rain.wav", "channel": "ambient"}


def test_diag_traces_the_cue_a_new_play_on_the_same_channel_replaces():
    diag = RecordingDiag()
    backend = PygameSoundBackend(_FakeMixer(), diag=diag)
    backend.play("/abs/rain.wav", "ambient", 1.0, 0.0, True)
    backend.play("/abs/wind.wav", "ambient", 1.0, 0.0, True)
    [stop] = [fields for stage, fields in diag.events if stage == "backend.stop"]
    assert stop == {"file": "/abs/rain.wav", "channel": "ambient"}


def test_diag_stays_quiet_for_a_sound_that_already_finished():
    # A one-shot that played out ended by itself; stopping its channel stops nothing.
    mixer = _FakeMixer()
    diag = RecordingDiag()
    backend = PygameSoundBackend(mixer, diag=diag)
    backend.play("/abs/hit.wav", "sound", 1.0, 0.0, False)
    [channel] = mixer._channels.values()
    channel.busy = False  # the one-shot played out; pygame's channel went idle
    backend.stop("sound")
    assert "backend.stop" not in diag.stages()


def test_diag_stays_quiet_when_the_replaced_cue_had_already_finished():
    mixer = _FakeMixer()
    diag = RecordingDiag()
    backend = PygameSoundBackend(mixer, diag=diag)
    backend.play("/abs/hit.wav", "sound", 1.0, 0.0, False)
    [channel] = mixer._channels.values()
    channel.busy = False
    backend.play("/abs/hit2.wav", "sound", 1.0, 0.0, False)
    assert "backend.stop" not in diag.stages()


def test_diag_traces_a_fade_out_once_as_the_stop_it_is():
    # pygame fades the cue and then leaves it to end; record the stop where it starts, and
    # don't record the same cue again when its channel is stopped afterwards.
    diag = RecordingDiag()
    backend = PygameSoundBackend(_FakeMixer(), diag=diag)
    backend.play("/abs/rain.wav", "ambient", 1.0, 0.0, True)
    backend.fade_away("ambient", 1.5)
    backend.stop("ambient")
    [stop] = [fields for stage, fields in diag.events if stage == "backend.stop"]
    assert stop == {"file": "/abs/rain.wav", "channel": "ambient"}


def test_diag_traces_a_music_stop():
    diag = RecordingDiag()
    backend = PygameSoundBackend(_FakeMixer(), diag=diag)
    backend.music("/abs/theme.ogg", "music", 1.0)
    backend.stop("music")
    assert diag.fields("backend.stop") == {"file": "/abs/theme.ogg", "channel": "music"}


def test_diag_traces_backend_play_exc_on_mixer_fault():
    # A mixer that decodes fine but faults on channel play -> EXC, and the line doesn't crash.
    class _DeadChannel:
        def play(self, *_a, **_k):
            raise RuntimeError("channel dead")

        def set_volume(self, *_a):
            pass

    mixer = _FakeMixer()
    mixer.Channel = lambda _index: _DeadChannel()
    diag = RecordingDiag()
    PygameSoundBackend(mixer, diag=diag).play("/abs/x.wav", "sound", 1.0, 0.0, False)
    fields = diag.fields("backend.play")
    assert fields["result"] == "EXC" and "channel dead" in fields["exc"]


def test_diag_traces_backend_select_no_device(monkeypatch):
    pygame = pytest.importorskip("pygame")
    monkeypatch.setattr(pygame.mixer, "get_init", lambda: False)

    def boom(*_a, **_k):
        raise pygame.error("no device")

    monkeypatch.setattr(pygame.mixer, "init", boom)
    diag = RecordingDiag()
    assert make_pygame_backend(diag=diag) is None
    fields = diag.fields("backend.select")
    assert fields["result"] == "none" and fields["reason"] == "no-audio-device"


def test_make_pygame_backend_reports_no_device(monkeypatch):
    pygame = pytest.importorskip("pygame")
    monkeypatch.setattr(pygame.mixer, "get_init", lambda: False)

    def boom(*_a, **_k):
        raise pygame.error("no device")

    monkeypatch.setattr(pygame.mixer, "init", boom)
    messages: list[str] = []
    assert make_pygame_backend(on_error=messages.append) is None
    assert any("no audio device" in message for message in messages)


def test_real_pygame_backend_smoke(tmp_path, monkeypatch):
    pytest.importorskip("pygame")
    monkeypatch.setenv("SDL_AUDIODRIVER", "dummy")  # no real device on CI/dev hosts
    wav = tmp_path / "s.wav"
    with wave.open(str(wav), "w") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(22050)
        handle.writeframes(b"".join(struct.pack("<h", 0) for _ in range(220)))

    backend = make_pygame_backend()
    assert backend is not None
    bus = SoundBus(backend)  # exercise the full bus -> real-mixer path
    bus.play(str(wav), "sound", 0.5, 0.2, loop=False)
    bus.music(str(wav), "music")
    bus.stop("sound")
    bus.flush()  # must not raise


def test_adjust_changes_live_volume_and_merges_pan():
    # Live re-level/re-pan (VIPMud #pc volume/pan, bass slideVol): adjusting one axis
    # must keep the other's last-known value.
    backend = PygameSoundBackend(_FakeMixer())
    backend.play("a.wav", "cue", 1.0, 0.0, False)
    channel = backend._channels["cue"]
    backend.adjust("cue", gain=0.5)
    assert channel.volume == (0.5, 0.5)  # gain changed, pan still centre
    backend.adjust("cue", pan=1.0)
    assert channel.volume == (0.0, 0.5)  # pan changed, gain kept
    backend.adjust("nosuch", gain=0.1)  # unknown channel: silent no-op


def test_all_loops_steal_releases_the_evicted_category():
    # With every physical channel holding a loop, a new cue must steal one -- but the
    # evicted category has to leave the maps, or two logical names alias one physical
    # channel and stop/adjust/is_playing on the old name act on the NEW cue.
    mixer = _FakeMixer(num=2)
    backend = PygameSoundBackend(mixer)
    backend.play("a.ogg", "loop-a", 1.0, 0.0, loop=True)
    backend.play("b.ogg", "loop-b", 1.0, 0.0, loop=True)
    backend.play("c.ogg", "loop-c", 1.0, 0.0, loop=True)  # forced steal
    survivors = {"loop-a", "loop-b"} & set(backend._channels)
    assert len(survivors) == 1  # exactly one owner was displaced and released
    evicted = ({"loop-a", "loop-b"} - survivors).pop()
    stolen = backend._channels["loop-c"]
    assert backend.is_playing(evicted) is False  # the old name no longer answers for the new cue
    before = stolen.stopped
    backend.stop(evicted)  # stopping the evicted name must not kill the new cue
    assert stolen.stopped == before


def test_a_cue_plays_the_number_of_times_asked():
    # pygame's loops counts the repeats after the first play, so three plays is loops=2.
    backend = PygameSoundBackend(_FakeMixer())
    backend.play("/abs/bell.wav", "sound", 1.0, 0.0, loop=False, times=3)
    backend.play("/abs/hit.wav", "other", 1.0, 0.0, loop=False)
    assert [loops for _sound, loops in backend._channels["sound"].played] == [2]
    assert [loops for _sound, loops in backend._channels["other"].played] == [0]


def test_music_plays_once_when_a_mud_asks_and_loops_by_default():
    mixer = _FakeMixer()
    backend = PygameSoundBackend(mixer)
    backend.music("/abs/town.ogg", "music", 0.5, times=1)
    backend.music("/abs/theme.ogg", "music", 0.5)  # a soundpack's background music
    assert mixer.music.played == [0, -1]


def test_pygame_fades_a_cue_in_and_away_as_far_as_it_can():
    # pygame can't trim or fade out a sound, but it can fade one in and fade one away.
    from genericmud.sound.bus import CueTiming

    mixer = _FakeMixer()
    backend = PygameSoundBackend(mixer)
    backend.play("rain.wav", "rain", 1.0, 0.0, True, timing=CueTiming(start=3.0, fade_in=1.5))
    channel = backend._channels["rain"]
    assert channel.played == [(("sound", "rain.wav"), -1, 1500)]
    backend.fade_away("rain", 2.0)
    assert channel.faded_out == 2000
    backend.adjust("rain", frequency=22050)  # no pitch in pygame: nothing happens, nothing breaks

