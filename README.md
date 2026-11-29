# Telegram Music Collector

A local Windows application for processing Telegram Desktop JSON exports. It finds shared links, identifies music and genres, builds local playlists, and—after explicit confirmation—syncs suitable YouTube videos to one private playlist.

The application does not connect to Telegram, monitor chats, or run in the background.

## How to use

1. In Telegram Desktop, open a chat → `⋮` → **Export chat history** → choose JSON. Media files are not needed.
2. Run `start.bat` and upload the JSON export to the local application.
3. Select the sender whose links you want to process.
4. The application compares links with its local database and shows new ones.
5. Select **«Проанализировать новые ссылки»** (Analyze new links). The app requests available metadata, classifies content and genres, and stores the results locally.
6. Review ambiguous links. You can manually approve suitable YouTube videos as music and assign a genre.
7. If you want YouTube sync, prepare and confirm the sync plan. The application creates one private playlist if needed and adds eligible videos.
8. On later imports, URLs already in the local database are not imported again.

## Install on Windows

1. Extract the project to a permanent folder.
2. Double-click `install.bat`. An internet connection is required to install Python packages.
3. Double-click `start.bat`. A browser should open. If it does not, go to <http://localhost:8501>.
4. Keep the terminal window open while using the app; it runs the local server. Press `Ctrl+C` in that window to stop it.

Python 3.10+ and Telegram Desktop are required.

You can also install and run from PowerShell:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
streamlit run app.py
```

## Content classification

| Link or result | Default handling |
|---|---|
| YouTube Music `/watch` | Music-track candidate |
| YouTube video in the `Music` category from the Data API | Music video |
| YouTube Shorts | Excluded from music playlists |
| Channel, playlist, or profile | Excluded |
| Regular YouTube video in another category | Not added automatically; can be reviewed manually |
| YouTube video with insufficient metadata | `needs_review`; not added automatically |
| SoundCloud track | Music candidate after oEmbed metadata is available |
| SoundCloud short link | Redirect is followed before classification |
| Other sites, social media, or articles | Excluded |

**YouTube limitation:** YouTube oEmbed provides a title and channel, but not the video's category. A YouTube Data API key is recommended to distinguish music from spoken-word videos more reliably. Without it, the app uses cautious title-based heuristics and leaves ambiguous videos for review.

## Genres and local playlists

- Genres are determined from YouTube tags or, when those are unavailable, public MusicBrainz tags.
- Music with an unknown genre is assigned `General`.
- Local playlists are maintained in SQLite:
  - `Рекомендации друга` (Friend Recommendations) is the master playlist.
  - Genre playlists such as `Rock`, `Jazz`, and `Electronic` are created when applicable.
  - `General` tracks are added only to the master playlist.
- YouTube and YouTube Music links with the same video ID are associated with one media record.

Only the master playlist is synced to YouTube. Videos are added in genre order, but YouTube does not support genre headings or sections inside a playlist. Local genre playlists remain in the app.

## YouTube Data API key (recommended)

1. Create a project in Google Cloud Console.
2. Enable **YouTube Data API v3**.
3. Create an API key.
4. Add it to the `.env` file next to `app.py`:

```env
YOUTUBE_API_KEY=your_key
```

5. Restart the application.

Do not publish the API key, `.env`, or Telegram export. Telegram exports can contain private conversations.

## YouTube and YouTube Music sync

The app uses the official YouTube Data API v3 to create and update YouTube playlists. They appear in YouTube and YouTube Music, but YouTube Music can play only videos supported by that service. There is no separate official YouTube Music playlist-management API in use.

To connect your account:

1. In Google Cloud, create a project and enable **YouTube Data API v3**.
2. Configure the OAuth consent screen. If the app is in testing mode, add your Google account as a test user.
3. Create an OAuth client of type **Desktop app** and download its JSON file.
4. Put the file in the project root as `client_secret.json`, or set `TMC_YOUTUBE_CLIENT_SECRETS` in `.env` to its path. This file is ignored by Git; do not share it in chat.
5. Run the app and select **«Подключить Google аккаунт»** (Connect Google account), then approve access.
6. Select **«Подготовить план синхронизации»** (Prepare sync plan). Review the number of additions and the videos/genres. After you confirm, the app creates one **private** playlist if needed and adds missing YouTube videos.

The synced playlist is named `Рекомендации друга` (Friend Recommendations). Videos are grouped by genre order, but YouTube does not support genre headings within a playlist. Local genre playlists are not created as separate YouTube playlists.

You can manually review videos that the YouTube API does not classify as Music, approve suitable ones as music, and assign genres. These decisions persist across reanalysis and can be undone.

Sync adds videos; it does not delete or overwrite existing playlists or playlist items. The OAuth token is stored in protected Windows credential storage. Disconnecting removes the locally stored token; to revoke access fully, use your Google account security settings.

Official references: [YouTube playlists.insert](https://developers.google.com/youtube/v3/docs/playlists/insert), [playlistItems.insert](https://developers.google.com/youtube/v3/docs/playlistItems/insert), and [YouTube Music playlist help](https://support.google.com/youtubemusic/answer/7205933?hl=en).

## SoundCloud

SoundCloud links can be imported and classified, but remote playlist sync is not implemented. According to SoundCloud's current official documentation, registering an API application requires an **Artist Pro** subscription. The app does not use unofficial authentication methods.

Source: [SoundCloud API application registration](https://developers.soundcloud.com/docs/api/register-app).

## Local data and privacy

- `tmc.sqlite3` stores links, classified media, and local playlists. It also stores the sender, date, and up to 4,000 characters of the message associated with a link.
- The Telegram JSON export is selected by the user for import; do not commit it to GitHub.
- The export is parsed locally. For metadata, the app sends link URLs to the relevant providers (YouTube/YouTube oEmbed or SoundCloud oEmbed); MusicBrainz lookups use track metadata. The complete chat conversation is not sent to these services.
- The URL and associated message text remain in the local SQLite database. Consider this before importing a private chat on a shared computer.
- Re-imports are deduplicated by normalized URL; repeated mentions are recorded as occurrences.

Do not publish Telegram exports, `.env`, `client_secret.json`, OAuth tokens, or `tmc.sqlite3`. These local files are listed in `.gitignore`, but review the files in every commit before publishing. Restrict the API key to the YouTube Data API v3 in Google Cloud.

## Command line

```powershell
python -m tmc.cli import "C:\path\result.json"
python -m tmc.cli stats
```

## Development and tests

```powershell
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

## Current limitations

- SoundCloud short links require a working redirect.
- MusicBrainz genres use community tags and may be inaccurate.
- Without a YouTube Data API key, regular videos may need manual review.
- SoundCloud playlist sync is unavailable; see the SoundCloud section above.
