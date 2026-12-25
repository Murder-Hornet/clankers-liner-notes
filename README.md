# Clanker's Liner Notes

A self-hosted music server and jukebox. It indexes the music on one Linux machine and
plays it through that machine's audio output, untouched, or on the computer or phone in your
hand. You control it from a phone, a browser, or a Linux desktop app on any computer on your network.

![The Linux desktop app: albums on the left, and what is connected to the current song on the right](docs/screenshots/desktop-app.webp)

- **Untouched audio:** gapless, and bit-perfect to the sound card for lossless files it can play. Reads FLAC, WAV, AIFF, MP3, Monkey's Audio, DSD and SACD images (DSD is converted unless your DAC takes it directly).
- **[Plays where you are](#play-it-where-you-are):** on the server, on the computer in front of you, or on your phone, also away from home over your own VPN or SSH tunnel. Lossless, or compressed with Opus for slow connections.
- **More rooms.** Turn a Raspberry Pi into a speaker, play in several rooms in step, or send music to Sonos and Chromecast.
- **Discord status.** Show what is playing in your profile, if you want to.
- **Support the artist:** a button leads to the artist's Patreon, Ko-fi, own shop, Bandcamp or website, whichever exist. You can set the link yourself, too.
- **One album, every version:** copies in other formats, remasters and deluxe editions are stacked as one album, and its page lets you pick which to play. Copies are matched by their songs as well as their title.
- **[Effects, if you want them](#shape-the-sound):** a dynamics expander for over-loud masters, two equalizers, tube warmth and a compressor, in any order. Off by default, and with them off not a sample is changed.
- **Your files, properly identified:** by tags, disc, or the number and lengths of the tracks. Your music files are only ever read.
- **Liner notes for everything:** producers, engineers, session musicians, studios and the story behind the record.
- **Runs by itself:** everything is looked up by your own server from public sources. No account, no cloud, no AI service.

## A look around

### Browse in any browser

Tiles or sortable lists, with filters for format, quality, length, genre and years.

![The Albums page in a browser, filtered to 1983 to 1995 and sorted by year](docs/screenshots/albums.webp)

In the Artists list, every album is a small cover, so each row is a preview and a bar chart at once.

![The Artists list, sorted by number of albums, with a strip of covers for each artist](docs/screenshots/artists.webp)

<details>
<summary>More: every song better than CD quality, sorted by year</summary>

![The Songs list with the quality filter set to Better than CD](docs/screenshots/songs.webp)

</details>

### Connections

While a song plays, a small card mentions one thing worth knowing, then goes away by itself. Open the panel to see
who made the song and where, who else recorded it, and which of your other albums share its people. Here,
Bowie's *"Heroes"* leads to versions by Moby and Widespread Panic, and to Thin Lizzy through producer Tony Visconti.

![The Connections panel for "Heroes" by David Bowie, beside the album](docs/screenshots/connections.webp)

Albums and artists have connections too, and each album lists everyone who made it. Click a name or a studio for its
history and your other albums it had a hand in.

![Who made Let's Dance: studios, producers, engineers and musicians](docs/screenshots/credits.webp)

### Play it where you are

Send the music to the server's outputs, to the computer running the desktop app, or to your phone, and switch in the
middle of a song. In the desktop app, this computer's own sound devices are listed first. Lossless streaming is
bit-perfect on a direct output, just as it is on the server.

![The Play on list in the desktop app: a USB DAC on this computer is chosen, with lossless sound quality, above the server's own outputs](docs/screenshots/play-on-desktop.webp)

On a slow connection, choose Opus at 320, 192 or 128 kbit/s: 192 needs about 0.2 Mbit/s. Coming songs are fetched early to
bridge short dropouts, and the signal path always tells you what was done to the sound.
[How it works, and how much data it needs](#playing-on-another-computer-or-phone).

![Three phone screens: choosing This phone with Opus 192, the player, and the signal path from a 24-bit FLAC file to the phone](docs/screenshots/play-on-phone.webp)

### Shape the sound

Five effects can be switched on one by one, adjusted while the music plays, and dragged into any order. Each has presets,
and you can save your own.

![The Effects page: the chain from song to output, with the dynamics expander and the curve of the parametric equalizer](docs/screenshots/effects.webp)

[What each one does](#effects).

### On a phone

![Four phone screens: albums, one album, the player, and connections](docs/screenshots/phone.webp)

### On the TV

A now-playing screen to read from the sofa, with the next songs in the queue. A record turns quietly in the background,
or shows a spectrum, or nothing at all.

![The now-playing screen: cover, song, progress and the next songs over a dark turntable](docs/screenshots/tv.webp)

<sub>Album covers belong to their respective owners and are shown only to illustrate the app. No music or artwork is included.</sub>

## Start

```
packaging/install-server.sh
```

This needs [uv](https://docs.astral.sh/uv/). It runs Clanker's Liner Notes as a background service for your user and prints the address.
To try it without installing anything: `uv run liner`.

1. Open the address, choose your music folder, and pick an output (bottom right).
2. If a firewall is on, allow the port for your network, for example
   `sudo ufw allow from 192.168.1.0/24 to any port 4680`. The rule covers both TCP (the app)
   and UDP (automatic discovery).

**Phone or tablet:** open the address and choose "Add to Home screen".

**Linux desktop app:** download the `.deb` from Settings → Other devices, on any computer on the
network, and install it with `sudo apt install ./liner-desktop.deb`. It finds the server by itself,
or takes an address. When your server has a newer version of the app, the app offers to
update itself: it downloads the new version from your server, your desktop asks for your password, and the app starts again.
That installs what your server hands out with administrator rights, so only use it with a server you trust. Media keys and the desktop's sound applet control the server. On other
distributions, run `desktop/liner-desktop` from a checkout and install PyGObject, GTK 3 and
WebKitGTK 4.1, plus NumPy, python-soundfile, Jeepney and libopus to play on that computer.

**Always-on machine:** a user service stops when you log out. For a headless box, run
`sudo loginctl enable-linger $USER` and `sudo usermod -aG audio $USER`, then reboot.

## Audio

- **Direct outputs** open the hardware exclusively at each file's own sample rate. Samples reach
  the driver exactly as stored. Unless you turn on [effects](#effects), there is no volume scaling,
  normalization, crossfade, dither or resampling. The badge in the player bar shows the live signal path.
- **Gapless:** consecutive tracks with the same sample rate are one continuous stream, even when
  the bit depth differs. MP3 encoder padding is removed. When the sample rate changes, the hardware
  clock must switch, so there is a short pause; no audio is lost.
- **DSD** is converted to 176.4, 88.2 or 44.1 kHz PCM (the best the output takes), with no gain or
  limiting, and labelled "Converted". If your DAC plays DSD, turn on "Send DSD unchanged (DoP)" for
  it and the original bits reach it untouched.
- **Formats an output cannot play** are refused with an explanation. You can allow conversion per
  output if you prefer to hear them anyway. It is then labelled "Converted".
- **Shared outputs** go through PipeWire or PulseAudio, for Bluetooth or mixing with other sounds.
  The mixer may resample.
- **Volume** is off by default, and can be turned on per output. If the sound card has its own hardware control,
  that is used and the digital audio is not touched. Otherwise the volume is calculated, and the signal path says so.
- **Yamaha receiver:** see below for turning the volume of the receiver itself up and down.
- While a direct output is playing, other programs cannot use that sound card. It is handed
  back a few seconds after playback stops, or about 15 seconds after you pause.

### Effects

Everything above describes playback with effects off, which is how it starts. Under **Effects** you can turn on:

| Effect | What it does | Some presets |
|---|---|---|
| Dynamics expander | For music mastered too loud. Lifts drum hits and moves loud and quiet passages further apart. It cannot restore peaks that were cut off in mastering, but it brings back contrast. | Loud modern master, Crushed, Just the drums |
| Console EQ | Bass, mid and treble knobs in the manner of a 1970s British mixing desk, with switchable frequencies and a low cut | Warm, Smile, Voices forward |
| Parametric EQ | Up to 10 bands of six shapes, edited by dragging points on the curve | Loudness, V shape, Small speakers |
| Tube warmth | The overtones of a tube amplifier: mostly even ones from single-ended designs, odd ones from push-pull. The hi-fi presets stay around or below 1%, up to 3% for the strongest; the page shows how much. Guitar amps are a group of their own. The presets are after the character of well-known tubes, not measurements of them. | 300B single-ended, KT88 push-pull, 12AX7 phono stage |
| Compressor and limiter | Holds back loud parts and lifts quiet ones | Car stereo, Party, Background music |

- They run in the order shown on the page, in 64-bit arithmetic, and a last limiter keeps peaks from clipping. Changes fade in without a click, and gapless playback stays gapless.
- The settings belong to the server, so they are the same for every output and everyone who controls it. The signal path shows **Effects** instead of **Bit-perfect** while any are on.
- DSD is converted to PCM while effects are on, also for DACs that take it directly.
- A desktop app needs version 1.16 or later for effects on its own outputs. Phones and browsers use their built-in audio processing, set up to match; only the compressor behaves slightly differently there.

### Yamaha receiver volume

Clanker's Liner Notes can control the volume and mute of a Yamaha AV receiver over the network. It uses the
XML protocol of models from before MusicCast, such as the RX-A840, and controls the main zone.

1. On the receiver, turn on **Network Standby** if you want it reachable after it has been switched
   off, and have it connected to the same network as the server.
2. Turn the receiver on and open Clanker's Liner Notes. It finds the receiver on the server's network by itself, and
   finds it again if its address changes. You can also enter the address in **Settings → Receiver volume**.
   If you remove the receiver there, Clanker's Liner Notes stops looking until you press **Find receiver**.

With more than one receiver on the network, Clanker's Liner Notes does not guess; pick one in Settings.

Each press is 1 dB; hold to keep going. Clanker's Liner Notes stops at the "Loudest level" (-20 dB unless you change
it). The buttons are in the player bar, and on phones in the full-screen player. Changes made with the
receiver's knob or remote show up within a few seconds.

To try it without a receiver, run `uv run python tests/fake_yamaha.py 8840` and connect to `127.0.0.1:8840`.

### Playing on another computer or phone

Click the speaker at the bottom right and choose where the music plays. There is one queue and one
place that plays at a time; switching carries on from the same moment.

- **Desktop app:** that computer's own outputs appear under "This computer". They work like the
  server's: gapless, and bit-perfect on direct outputs with lossless sound quality. Any phone or browser
  can pick them too, unless you turn off "Allow playing on this computer" in the app's menu.
- **Phone or browser:** choose "This phone" or "This browser". The browser and the phone's own mixer
  have the last word on the sound, so this is never bit-perfect. Songs follow each other closely, but
  only the desktop app and the server join them without any gap.

| Sound quality | Data needed for CD-quality music |
| --- | --- |
| Lossless (FLAC), the usual choice for computers | 0.6 to 1.1 Mbit/s; high-resolution albums 2 to 6 |
| Opus 320 kbit/s | about 0.35 Mbit/s |
| Opus 192 kbit/s, the usual choice for phones | about 0.2 Mbit/s |
| Opus 128 kbit/s | about 0.15 Mbit/s |
| Uncompressed (desktop app only) | 1.4 Mbit/s; high-resolution albums up to 9 |

FLAC sends exactly the same samples as uncompressed. Opus is lossy and always 48 kHz; browsers that
cannot play it get MP3 at the same bit rate. Coming songs are fetched early, so short losses of the
network are not heard. If the other computer stays away for 45 seconds, or a phone for 3 minutes, the
music pauses; it never moves to the server's speakers by itself.

Point at the format display in the player to see how much data is being used: right now, on average over
the last minute, and in all. On a phone, tap it.

**Away from home**, connect the phone to your own VPN (WireGuard or Tailscale, for example) and open the
server's address as usual. If a firewall is on, allow port 4680 from the VPN's addresses as well.
An SSH tunnel works too: `ssh -N -L 4680:127.0.0.1:4680 you@server`, then point the app at `127.0.0.1:4680`.

### A speaker for another room

A Raspberry Pi or other small computer with Debian, Ubuntu or Raspberry Pi OS becomes a player without a
screen. Connect a DAC or amplifier to it and run, with your server's address:

    curl -fO http://192.168.1.20:4680/download/liner-player.deb && sudo apt install ./liner-player.deb

It finds the server on its network, starts with the computer and appears under **Play on**. To name it, or to
give the server's address, edit `/etc/default/liner-player` and run `sudo systemctl restart liner-player`.
`liner-player --list` shows its sound outputs, and `journalctl -u liner-player` what it is doing. To update it,
run the same command again.

- **Volume** is variable at first and starts at 40%. It is calculated with dither at the DAC's full resolution.
- **Fixed level:** switch off **Volume control** for the output under **Play on**. The samples then arrive
  untouched and at full level, so turn your amplifier down first. The same switch exists for the server's and
  the desktop app's outputs, where the level is fixed to begin with.
- Songs the DAC cannot play are converted. Switch that off there too if you prefer to be told.
- If a sound card has a volume of its own that is set low, raise it once with `alsamixer` on that computer.

### Several rooms in step

Under **Play on**, press an output to play only there, or tick several: the server's own, desktop apps,
`liner-player`s, Sonos and Chromecast, one output for each computer. They share one queue. Each has its own volume,
and the main volume moves them all and keeps their balance.

There is no multicast, which many Wi-Fi networks carry badly. Each player fetches the song by itself, measures
the server's clock, and is told the moment the song starts. It compares that with what its sound card is
playing and corrects by a few samples in two thousand when they drift apart, so rooms are in step but not bit-perfect. In tests with simulated
sound cards that disagreed on speed, rooms stayed within 2 ms. Over a real network the clocks add to that, usually about a millisecond.

Players and the server work best on a network cable. Wi-Fi works too, but turn off power saving for it on
the computers that take part (`sudo iw dev wlan0 set power_save off`): a dozing Wi-Fi card answers a tenth of a second late.

- If a room sounds late because its amplifier or TV adds a delay, set **Timing** for it.
- A room that loses the network plays on from what it has, or rejoins at the right moment. If the first room
  disappears, another takes over.
- Between songs with different sample rates there is a pause of a second. DSD is converted.

### Sonos and Chromecast

Under **Play on**, press **Find speakers**, or enter an address. The server looks for them on its own network. They fetch each song from the server,
so they must be able to reach its port 4680.

- Sent as FLAC: up to 48 kHz for Sonos and 96 kHz for Chromecast. Higher rates are converted. MP3 (Sonos) or
  Opus (Chromecast) can be chosen for weak Wi-Fi.
- The next song is handed over early, so that the speaker can follow on without a gap if it supports that.
- The volume is the speaker's own.
- Tick several Sonos players and they are joined as a Sonos group, exactly together. Only the players you tick play:
  others that were grouped with them in the Sonos app are let go.
- Beside a Chromecast or players of another kind, a speaker is started at the same moment but keeps its own time.
  Expect a few tenths of a second between them. **Timing** moves one earlier or later.
- Effects do not apply to them.

This was built from the protocols and tested with simulated devices (`tests/fake_speakers.py`).

## Updating the server

**Settings → Versions and updates** shows which version the server, the desktop app and the players run. Once a day the
server asks GitHub whether there is a newer version, and **Check for server updates** asks right away. Only that question
is sent, and the daily check can be switched off there.

**Update server** downloads the new version, installs it and restarts. The music stops meanwhile. If the new version does
not start, the previous one is put back. Your index, playlists and settings are not touched, but changes you made to the
program's own files are replaced. Anybody who can open the app can press the button; it only ever installs this project's
`main` branch.

It works for servers set up with `packaging/install-server.sh` from a download. In a Git checkout, run `git pull` and
`packaging/install-server.sh` instead.

## Discord status

The desktop app can show the song, artist and cover in your Discord profile: **menu → Show what is playing on
Discord**. It is off unless you turn it on. The Discord app has to run on the same computer.

Discord needs an Application ID, once: create an application at <https://discord.com/developers/applications>,
name it as it should appear after "Listening to", and paste its ID when asked. The ID is not a secret. If you
distribute your own copy, put it in `APPLICATION` in `liner/discord.py` and nobody else needs one. Covers come from the
Cover Art Archive, for albums that were identified. The status disappears when the music pauses.

## Now-playing screen

`http://<server>:4680/display` fills a screen with the cover, song, progress and the next 12 songs. It
only shows; it cannot control anything. Open it in any browser, or, on a server without a desktop, put it
on a connected monitor:

    sudo packaging/install-display.sh

It starts with the computer. Ctrl+Alt+F1 shows the text console and Ctrl+Alt+F7 the screen. Add
`--uninstall` to remove it. Sound does not go through it, so playback is not affected.

Choose what moves behind it under **Settings → Other devices**: a turntable whose arm follows the song
(still or spinning), the song's own spectrum, or nothing. The still one needs the least from the graphics chip. The spectrum is worked out from the file by a separate, low-priority
process and never touches the audio that is playing.

## Library

FLAC, WAV, AIFF, Monkey's Audio (`.ape`), MP3 and DSD (`.dsf` and uncompressed `.dff`). Files are only ever read, never
changed. Settings lists any music files that cannot be read.

- **One file per album:** a FLAC, WAV, AIFF or `.ape` with a `.cue` sheet appears as separate songs and plays
  without gaps. If the folder also holds the songs as separate files, only those are shown.
- **SACD images (`.iso`)** are read directly, with the disc's own titles. Compressed (DST) discs
  are decoded to their exact original bits by `liner/dst.c`, which the installer compiles.

- Metadata comes from tags, then RIFF/AIFF text chunks, then `Artist/Album/01 - Title` naming.
- `CD 1`/`CD 2` subfolders become one album. Compilations are recognised without an album artist tag.
- Covers come from image files in the folder, embedded art, then the Cover Art Archive.
- Folders are rechecked every 30 minutes, or with "Scan now". Moved files keep their playlists.
  An unmounted disk does not empty the library.

**Songs** and **Albums** can be filtered by format, quality, length, genre and year, and sorted by any column.
Play and Shuffle there use everything that matches, up to 1,000 songs.

**The queue** is shared by everyone. *Play next* puts a song or album right after the current one, *Add to queue* at
the end, and songs in the queue can be dragged by their handle. Under **Settings → On this device**, choose whether
picking a song plays it at once, adds it to the queue, or plays it next.

**Online information** comes from MusicBrainz (credits, studios, band members, songwriters, release
dates) and Wikipedia (biographies, personnel, recording details, album articles). Songs whose title another
artist in the library also uses are looked up on [LRCLIB](https://lrclib.net), to compare their lyrics. Only artist names,
album and song titles, and public IDs are sent.
To find an artist's shop, the server also reads the front page of the official website that MusicBrainz lists.
MusicBrainz allows one request a second and Wikipedia ten a minute, so a large library takes hours
the first time. Giving a contact address in Settings, which is optional and is sent to those sites,
raises the Wikipedia limit to 200; whatever is
playing goes first. You can turn this off in Settings.

**Who made it** on an album's page lists its studios, producers, engineers, session musicians and
artwork, with the story of the recording where Wikipedia tells it. Click a name for that person's or
studio's history and everything else in your library they worked on. The same facts show beside the
playing song and on the TV screen. The server collects all this by itself, also for music you
add later; it needs only internet access, no account and no AI service.

**Connections** links the playing song, an album or an artist to the rest of your library: other
recordings of a song, bands that share members, and shared players, producers, engineers and
studios. People are only linked when MusicBrainz or Wikipedia identifies them, never by name
alone, so gaps are possible. A shared title does not make two songs the same: they are linked when MusicBrainz
lists them as one work, or when their songwriters or lyrics agree, and not when the lyrics clearly differ. Lyrics
come from the files or LRCLIB, and only a numeric fingerprint of them is kept.

**Moving to another server**: Settings → *Move to another server* exports everything that was looked
up, with its pictures, to one file. On the other server, add the music, let the scan finish and
import the file. Albums are recognised by their files or their track lengths, so folders may
differ. Playlists, settings and your music are not in the file.

**Back**: the arrow at the top returns to the previous page exactly as it was left: same place, sorting and filters.

**Lists**: Artists shows one small cover per album, to the same scale in every row. In all lists, names get the most room and wrap instead of being cut off. Drag a column's edge to resize it, or double-click the edge to reset the page's columns.

### Albums without proper names

Files called `Track01.flac` with no tags are identified by the shape of the album:
how many tracks there are and how long each one is. A CD rip also gives the disc's
table of contents, which MusicBrainz can look up. A cue sheet and the folder name
help to choose between candidates. If two different albums fit equally well, Clanker's Liner Notes
leaves the album alone.

Names from your tags are kept. To correct an album yourself, open it and choose
**⋯ → Identify album**. That changes what Clanker's Liner Notes shows, never the files.

## Security

There is no login: anyone on your network can control playback, edit playlists, add or remove
music folders, and see folder names on the server. Do not expose the port to the internet; use
a VPN such as WireGuard or Tailscale. Requests from other websites are blocked, and only
local-looking host names are accepted. To use another name through a reverse proxy, add it to the
`allowed_hosts` setting:

```
sqlite3 ~/.local/share/liner/liner.db "INSERT OR REPLACE INTO settings VALUES ('allowed_hosts','[\"music.example.com\"]')"
```

## Development

```
uv run pytest
```

`tests/test_engine.py` records what is sent to ALSA and compares it with the source, sample by sample.

| Path | What it does |
| --- | --- |
| `liner/engine.py`, `alsa.py`, `reserve.py` | Playback, in its own process |
| `liner/effects.py`, `effects.c`, `web/js/effects.js` | Effects: settings, sound processing, and the same for browsers |
| `liner/player.py` | Shared queue and transport |
| `liner/speakers.py`, `speaker.py`, `stream.py`, `web/js/here.js` | Playing on other computers and phones |
| `liner/scanner.py`, `tags.py`, `art.py` | Indexing |
| `liner/enrich.py`, `connections.py` | Online information and connections |
| `liner/server.py`, `library.py`, `db.py` | HTTP and WebSocket API, queries, storage |
| `liner/web/` | Web app, no build step |
| `desktop/`, `packaging/` | Desktop client, `.deb`, service installer |

The interface font is Schibsted Grotesk, under the SIL Open Font License (`liner/web/fonts/OFL.txt`).
