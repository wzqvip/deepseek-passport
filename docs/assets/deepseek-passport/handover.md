<p align="right">
  <a href="handover.zh_CN.md">简体中文</a> · <strong>English</strong>
</p>

# Handover

What this device is, how to flash it, how to use it, and — the part that matters most — what has been
verified and what has not.

## Current checkpoint — 2026-11-27: a remote first

The owner chose the direction on 2026-11-27: **a pocket remote for agents on the computer, voice optional
and off by default.** `CONFIG_PASSPORT_VOICE` (menuconfig → DeepSeek Passport) is `n` by default; with it
off, the chat and speech workers never start, OK on the pet opens the work screen, and "speak" notifications
fall back to the chime. Turning it on restores the push-to-talk conversation unchanged.

On the work screen a question without options offers Continue / Stop / Retry / Open on the computer (labelled in Chinese), with Continue selected:
**chime, OK** is the common case. Stop (and any `stop`/`cancel`/`deny`-style action) needs a second OK; the row
says so. Several publishers can wait at once (`session`), the corner shows `+N` for the others, and answering
one brings the next forward. [`tools/passport_dsh.py`](../../../tools/passport_dsh.py) connects DSH; see the
[bridge contract](bridge-protocol.md#remote-defaults-and-sessions-2026-11-27).

Build: both `CONFIG_PASSPORT_VOICE=n` and `=y` build with ESP-IDF 5.5.3; static DRAM use fell from 177,058 to
170,202 bytes with voice off. Host tests: PASS. **Device: not flashed or tested.** Unverified: the DSH adapter
against a running DSH, the runtime heap gained, and the two-press stop on the panel.

## Current checkpoint — 2026-10-31

This revision repairs page/gesture ownership, QR lifetime, duplicate work polls, physical answer
submission, bridge authentication and voice request/result races. Direct short-utterance STT/TTS,
a fixed pet persona and one bounded prior exchange are implemented; see
[voice back ends](voice-backends.md) for configuration and the three-second RAM limit.
The [bridge contract](bridge-protocol.md) supersedes older protocol descriptions below.

Long UP enters persistent settings; long DOWN enters work; long OK returns to the parent page
(setup returns to settings, settings/work return home). Network updates do not replace settings/setup.
Speech requests are queued; accepted is not equivalent to played. Standby now means **connected,
backlight off**, waking on key activity. Deep sleep is explicitly refused until all resource producers
can be stopped safely. This fixes unsafe teardown rather than claiming low-power acceptance.

Current source changes require fresh device acceptance. Earlier observations below describe older
firmware and must not be read as validation of this build. Desktop task publication and answer retrieval
work through the companion API; automatic mirroring of an existing DSH session remains unimplemented.
No new provider credentials were read or stored, and no live paid requests were run in this revision.

## 1. What it is

A pocket-sized DeepSeek companion on an ESP32-C3. Its home screen is a pixel pet that breathes and
blinks. Hold a button, speak, and release: the recording is transcribed, sent to DeepSeek, and the answer
comes back on the screen and out of the speaker. Speech to text and text to speech can run either through
a companion bridge on the local network or directly from the device to a configured provider; direct
recording is limited to a few seconds of PCM because there is no PSRAM, and the bridge carries longer
turns. A second screen shows a work session published by the companion — task, progress and a question
with options — answered with the same three buttons. It provisions itself over a hotspot with a QR code and
a web console, and its standby turns the backlight off while staying connected.

Two limits are stated here rather than discovered later: the work screen shows tasks the companion
publishes, which is not the same as mirroring an existing DeepSeek Harness session, and deep sleep is
refused because no producer-stop handshake exists yet.

The interface is this application's own: the upstream demo's menu, screens and visual shell were removed,
not renamed. Nothing under `main/` or `tests/` mentions `demo` any more.

## 2. Flashing

Requires ESP-IDF 5.5.3 activated.

```bash
idf.py -p <port> flash monitor      # build and flash from source
```

Or flash the verified merged image, which contains the bootloader, the partition table and the
application, and can be written to a blank board in one command:

```bash
esptool.py --chip esp32c3 write_flash 0x0 FoloToy-AI-Passport-full.bin
```

The repository's `tools/validate.sh --firmware` produces that file under `build/`. It is not committed:
it is a build artifact, not source.

**Never run a full-chip erase.** The Wi-Fi credentials and the API key live in NVS and a full erase
destroys them; `idf.py flash` in segmented form does not.

## 3. Using it

On the home screen:

| Gesture | What it does |
| --- | --- |
| **Hold OK, speak, release** | A spoken turn: record → transcribe → ask DeepSeek → answer on screen and spoken |
| Hold DOWN | Work mode, and stays there until a long OK comes back |
| Hold UP | **The settings menu**, and stays there until a long OK comes back. It shows the network, its address and the web address permanently, and offers the setup screen, the screen brightness, a spoken test of the voice path, and standby. The menu remembers where it was left |
| Double-press UP | Connected standby: backlight off, waking on key activity |

Inside the settings menu: UP and DOWN move, OK chooses, a long OK comes back to the pet. Inside work
mode: UP and DOWN move the selection, OK answers, a long OK comes back.

The top-right corner shows whether the device is on a network and how well, next to the battery: the word
`WiFi` with three bars lit from the signal, or `--` with none lit when there is no association.

On the work screen: UP and DOWN move the selection, OK confirms, holding OK goes home.

On the setup screen: OK goes home. While it is open the device runs its own hotspot
(`Passport-91E1`, WPA2) and serves a configuration page at `http://192.168.4.1/` — every setting the
serial console can change, without a cable. Joining the hotspot usually opens that page by itself,
because the captive-portal probes are answered. The password is ten characters from an alphabet with
`i`, `l`, `o`, `0` and `1` removed, because it is read off a small screen and typed by a person.

If a phone will not connect, ask the device first: `prov status` reads the access point's configuration
back **from the radio**, prints the driver's mode, and reports whether it agrees with what the screen
shows. A disagreement there means nothing typed will ever work, and it is a different problem from a
mistyped character. `prov events` then lists the last eight access-point events with uptimes, and every
client departure carries the Wi-Fi reason code in words — "4-way handshake timed out: the password did
not match" is a different problem from "the client left on its own: often no internet on this network",
and from no attempt at all. `prov clients` shows who is associated right now.

**The hotspot is not needed to configure the device.** The web console also answers on the station
interface, so any phone or computer on the same network can open `http://<the device's address>/` and use
every setting. This was verified from a host on the same LAN, and it is the first thing to try when the
hotspot will not cooperate.

The serial console at 115200 baud is the whole diagnostic surface: `help` lists the commands and the
[serial console document](serial-cli.md) explains the two contracts they keep. `ui audit` is the one
worth knowing about: it walks every screen and reports any label whose font cannot draw its text.

## 4. The bridge

The device is a thin terminal. Speech recognition, the model call and speech synthesis all go through a
companion process on the local network, which is what `bridge_url` points at. Its contract is
[the bridge protocol](bridge-protocol.md), and [`tools/mock_bridge.py`](../../../tools/mock_bridge.py)
is a stand-in that implements every endpoint so the device can be exercised without one:

```bash
python tools/mock_bridge.py --port 8080 --scenario running
# then, on the device:
#   config set bridge_url http://<this host>:8080
#   config save
```

`tools/check_device_qr.py` compares the join code the device prints against an independent
implementation, which is how the symbol was verified without a camera.

**What the bridge still needs to be real**: the provider calls behind `/voice/transcript` and `/speak`,
and the desktop session behind `/work-status`. The device side of all of it is written and verified
against the stand-in; a real deployment is a matter of implementing three HTTP endpoints on a computer,
with no firmware change.

## 5. Verified, with the evidence

| Area | What was verified | How |
| --- | --- | --- |
| Home screen | Its own design: pet, bubble, battery, hint, and nine distinct expressions | `ui names`, `ui get`, stepping every mood on the device |
| Chinese text | Every label is drawn with a font that has its glyphs | `ui audit` — written for this, and it failed before the fix |
| Voice turn | Hold → streamed audio → transcript → DeepSeek → spoken answer → turn closed | Byte-exact on the bridge (231,040 bytes = 7.2 s), transcript returned, 1,023-byte reply in 2,796 ms, `audio status` showing the microphone shut during playback |
| Audio paths | The microphone is never open while the speaker plays | The arbiter, its host test, and the device reporting `owner=playback, microphone=closed` mid-sentence |
| Spoken answers | Synthesised audio plays as it arrives, holding the path for the whole utterance | 16,000 samples played for a 1 s tone; path released afterwards |
| Work mode | A status document renders, the buttons select, the answer is posted | Against a real HTTP server on the local network, with the server's own log as the witness |
| Announcements | Chimes on a question or a finish, silence otherwise | Silent for ten seconds of a running task, chime when the state changed |
| Provisioning | Hotspot, captive portal, QR code, web console | The page rendered and saved a submission; the QR symbol matched the reference implementation cell for cell and the drawn pixels matched the encoder |
| Web console | Every setting editable from a phone, secrets never rendered | 19 inputs generated from the schema, and the page contains neither stored secret |
| Configuration | 19 fields, NVS-backed, secrets masked | Host tests plus the console |
| Standby | Idle screen-off, wake on a key without acting on it, deep sleep with an orderly shutdown | Timed idle-off, an injected press that only lit the screen, and a sleep that the panel and codec survived |
| Validation | 17 C tests, 6 Python contract tests, a clean firmware build, a verified merged image | `tools/validate.sh` step by step; the merged image checked against the partition table |

## 6. Not verified

Three of these need a person, and one needs a piece of equipment.

**Whether a phone can read the join code off the glass.** The symbol is verified twice — cell for cell
against an independent implementation, and the drawn pixels against the device's own encoder — so what
remains is optical: the contrast, the size on a 240-pixel-wide panel, and the camera.

**Waking from deep sleep by a key press.** The wake source is armed and the device has been observed
sleeping and coming back on a timer. Pressing a key is a hand on the device, which this session does not
have.

**Whether the chimes sound right.** They are measured — the waveform against the C library's sine, the
pitch by counting zero crossings — but nobody in this work has heard them.

**Standby current.** This needs an external USB power meter, as the measurement plan has said from the
start. No figure is invented here.

**The silence threshold against a real speaker.** The device measures its room at start-up and sets the
threshold from that measurement, twice the room's peak. The room was measured; a person speaking into
this microphone was not, so the margin is a documented heuristic rather than a tuned value.

**The real providers.** Everything provider-shaped was verified against the stand-in bridge. The device
has never spoken to a commercial transcription or synthesis service, and the deferred question of which
one is still open.

## 7. Honest debts

- **Memory is the binding constraint.** The largest free block at rest is about 34 KB, and a TLS
  session needs most of it. Adding a feature means finding memory for it first; this document exists
  partly because that lesson cost a reboot loop and a TLS regression on the way.
- **Half duplex is permanent on this board.** There is no acoustic echo cancellation, so the
  microphone is shut whenever the speaker is not. Interrupting an answer means cancelling it, and the
  device must not be asked to listen and speak at once.
- **The mask oracle gap.** Which of the eight masks the encoder *should* choose has never been checked
  against an oracle: `segno` disagreed with the specification about a padding byte. What is verified is
  that the drawn symbol is valid under the mask the device claims.
- **OTA is not implemented**, deferred by the owner's decision.
- **The work-mode screen has no bridge behind it yet** in the sense that a real desktop session does not
  feed it; the protocol is written and the device side is verified.

## 8. Where things are

| Path | What |
| --- | --- |
| [`requirements.md`](requirements.md) | What was asked for, decomposed, with the open questions |
| [`architecture.md`](architecture.md) | Hardware constraints, the memory budget as measured, the system shape |
| [`roadmap.md`](roadmap.md) | Milestones and exit criteria |
| [`voice-backends.md`](voice-backends.md) | The provider survey behind the voice decision |
| [`bridge-protocol.md`](bridge-protocol.md) | The device-to-companion contract |
| [`serial-cli.md`](serial-cli.md) | The console, and the two contracts it keeps |
| [`troubleshooting.md`](troubleshooting.md) | Symptoms the owner reports, and the console reading that separates their causes |
| [`progress-log.md`](progress-log.md) | Every session: what was built, what was measured, what was wrong |
| [`main/`](../../../main) | The application, one module per concern |
| [`components/bsp/`](../../../components/bsp) | The board support package, upstream and reused |
| [`tools/`](../../../tools) | The gate, the fixture generator, the stand-in bridge, the QR checker, and the console driver |
| [`tools/passport_bridge.py`](../../../tools/passport_bridge.py) | **The companion bridge**: speech-to-text, the spoken answer, and the work screen's document. `--fake` needs no key, SiliconFlow is the default, DashScope is the Mandarin-quality alternative |
| [`tools/start_bridge.py`](../../../tools/start_bridge.py) | Starts the bridge on the address this computer actually has, and prints the device commands that point at it — the answer to a stale address, which otherwise looks exactly like broken firmware |
| [`tools/mock_bridge.py`](../../../tools/mock_bridge.py) | The minimal stand-in used to verify the device's half of the protocol before the real bridge existed |
| [`tools/passport-console.ps1`](../../../tools/passport-console.ps1) | Drives the device's serial console: waits for the prompt instead of sleeping, so a reading is repeatable rather than intermittent |

The progress log is the honest record. It contains the mistakes as well as the results — three wrong
diagnoses retracted, a reboot loop shipped and fixed, a protocol document corrected after it turned out
to describe a defect that never existed. That is deliberate: a record that only lists successes is not
evidence of anything.
