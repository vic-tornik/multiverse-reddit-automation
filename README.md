# Multiverse Reddit Relay

A Reddit-only RSS-to-Discord webhook relay for One Piece, Ben 10, Doraemon, Pokémon and Tensura. Runs on GitHub Actions; no VPS or always-on PC required.

## Important design notes

- Reddit RSS is polled on a GitHub Actions schedule. GitHub may delay scheduled runs; 10 minutes is a target, not an exact SLA.
- Discord webhook URLs are stored as GitHub Actions Secrets, never in `config.json`.
- `dashboard/index.html` is a local configuration editor. It exports `config.json`; it does not provide live remote editing or store secrets.
- Content classification from RSS metadata is best-effort. Reddit RSS does not consistently expose every media field. Some image/video posts may be categorized as `other` or `discussion`.
- The relay does not download or rehost media; it links to Reddit and includes an image embed when a direct image URL is discoverable.
- Respect Reddit's terms, subreddit rules, rate limits, and copyright. Do not use this to scrape private communities.

## 1. Create Discord webhooks

For every destination channel you want:
1. Discord → channel settings → Integrations → Webhooks → New Webhook.
2. Name it, select the channel, and copy its URL.
3. In GitHub, add the URL as a repository Secret using the exact secret name in `config.json` route values and `.github/workflows/reddit-relay.yml`.

Example secret names are already mapped for five franchises × five categories:
`ONE_PIECE_IMAGE_WEBHOOK`, `ONE_PIECE_VIDEO_WEBHOOK`, `ONE_PIECE_DISCUSSION_WEBHOOK`, `ONE_PIECE_NEWS_WEBHOOK`, `ONE_PIECE_OTHER_WEBHOOK`, and equivalent `BEN10_`, `DORAEMON_`, `POKEMON_`, `TENSURA_` names.

You do not need to create 25 webhooks if you do not want 25 channels. Reuse the same secret name in multiple route fields in `config.json`, or leave unused routes blank. Add a GitHub Secret only for each distinct destination webhook.

## 2. Create the GitHub repository

1. Create a repository on GitHub (public is usually easiest for free Actions usage; do not put secrets or private data in it).
2. Upload all files and folders from this project, preserving paths.
3. Repository → Settings → Actions → General → Workflow permissions → enable **Read and write permissions**. This is needed to commit `data/seen.json` so duplicate detection survives between runs.
4. Repository → Settings → Secrets and variables → Actions → New repository secret. Add the webhook secrets you chose.
5. Actions tab → enable workflows if GitHub asks.
6. Run **Reddit to Discord** → Run workflow once to test.

## 3. Set up the dashboard

Open `dashboard/index.html` locally in a browser, or enable GitHub Pages:
- Repository → Settings → Pages → Deploy from branch → `main` → `/dashboard` (if available in your Pages configuration; otherwise publish from a `docs` folder or use the included file locally).
- Load `config.json` in the dashboard.
- Edit subreddits, keywords, minimum score, enabled state and routes.
- Download the updated `config.json`, then upload/commit it back to the repository.

The dashboard is deliberately a static config editor. It does not hold a GitHub personal access token, and it does not modify the repository directly. This avoids exposing powerful credentials in browser code.

## 4. Configure routing

`config.json` has franchise-specific routes:
- `image`
- `video`
- `discussion`
- `news`
- `other`

Each route value is the name of a GitHub Actions Secret, not the webhook URL itself. Set it to an empty string to disable a category. Set two or more categories to the same secret name to send them to the same Discord channel.

Example:
```json
"routes": {
  "image": "ONE_PIECE_MEDIA_WEBHOOK",
  "video": "ONE_PIECE_MEDIA_WEBHOOK",
  "discussion": "",
  "news": "ONE_PIECE_UPDATES_WEBHOOK",
  "other": ""
}
```
If you use this example, add matching environment mappings to the workflow file or retain the existing names and map your secret accordingly.

## 5. Configure filters

For each franchise:
- `include_keywords`: blank means allow all; otherwise any listed phrase must appear in title/summary.
- `exclude_keywords`: if any phrase appears, skip the post.
- `minimum_score`: RSS often does not expose score. Missing score is treated as 0, so a positive threshold may exclude posts unless Reddit includes score metadata.
- `subreddits`: use `name` and `sort` (`new`, `rising`, `top`, `controversial`).

Global settings:
- `poll_interval_minutes`: workflow schedule is configured separately in `.github/workflows/reddit-relay.yml`. Change both if you change the interval.
- `max_posts_per_feed_per_run`: max entries checked per subreddit each run.
- `max_age_hours`: reserved for future age filtering in this starter version.

## 6. Test safely

1. Start with only one webhook secret and one subreddit enabled.
2. Set unused route fields to `""`.
3. Run the workflow manually.
4. Check Actions → latest run → logs.
5. Verify the Discord message.
6. Add remaining channels and franchises gradually.

## 7. Change schedule

Edit:
```yaml
schedule:
  - cron: "*/10 * * * *"
```
Examples: every 5 minutes `*/5 * * * *`; every 15 minutes `*/15 * * * *`; hourly `0 * * * *`.

GitHub scheduled workflows can be delayed, especially during high load. They are not real-time delivery.

## 8. Troubleshooting

- **No messages:** confirm the subreddit exists, the route has a secret name, and the corresponding GitHub Secret exists.
- **Webhook 401/404:** recreate the webhook and update the secret.
- **Duplicates:** ensure workflow write permissions are enabled and `data/seen.json` commits successfully.
- **Images missing:** Reddit RSS may omit direct media metadata. The post link is still included.
- **No score filter effect:** Reddit RSS may not include score. Keep minimum score at 0 unless logs confirm score metadata is available.
- **Workflow disabled:** GitHub may disable scheduled workflows in inactive public repositories. Run manually or make a repository activity update.

## Security

Treat webhook URLs like passwords. Never paste them into issues, chat, screenshots, or committed files. If exposed, regenerate them in Discord immediately.
