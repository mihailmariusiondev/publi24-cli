# Coverage: Publi24.ro site features and their CLI commands

Evidence: the logged-in account menu and the page scripts (static), plus one paced capture of the account pages in the
browser on 2026-12-15 (read only; the pages are shells for web components that call the site's own `/mapi/`
JSON endpoints). Statuses: **done** (before this audit), **added** (this audit; read live through a scratch copy of
the working tree), **not verified** (a write whose request was not sent), **impossible** (no route without a browser, payment or a confirmation sent to the
account holder), **out of scope**.

| Site feature | Command | Status |
|---|---|---|
| Real-estate search with filters and sort | `search` | done |
| Listing page | `detail` | done |
| Price history kept locally; changes between snapshots | `snapshot`, `diff`, `history` | done |
| Public page payload | `raw` | done |
| Other categories (cars, jobs, animals, ...) | | out of scope (real estate only) |
| Session from the user's Chrome files | `auth-import`, `auth-status` | done |
| My ads: active, inactive, waiting, rejected | `my-ads --list` | done |
| One own ad (edit form values, photos) | `ad` | done |
| Per-day statistics of an ad | `stats` | done |
| Messages: inbox, sent, one ad's | `inbox` | done |
| Reply in a conversation | `reply` | done |
| Read the messages inside one conversation | | not verified (the account has no conversation, so the page was never seen) |
| Change price or description | `edit-ad` | done |
| Add, remove, reorder photos | `photo-add`, `photo-remove`, `photo-order` | done |
| Deactivate (with the site's reason), activate, remove an ad; switch auto-renew | `ad-action ID deactivate\|activate\|remove\|auto-renew` | added (not verified to prove the writes; the preview was read live) |
| Cheap counters: ads, messages, notifications, auto-reposts, jobs | `counters` | added |
| Account profile | `profile` | added |
| Saved phone numbers | `phones` | added |
| Notification settings, read | `notification-settings` | added (change: not verified) |
| Notification list | `notifications` | added |
| Saved searches (search agents) | `saved-searches` | added |
| Followed sellers | `followed-users` | added |
| Credit balance | `credits` | added |
| Credit transaction history | `transactions` | added |
| Loyalty points and missions | `loyalty`, `missions` | added |
| Billing addresses, read | `billing-addresses` | added (edit: not verified) |
| Saved payment cards, read | `cards` | added (add or delete a card: impossible, card form) |
| Ads that can be sent by courier | `courier-ads` | added |
| Order a courier pickup | | not verified |
| Favorite ads list | | not verified (server-rendered page; the account holds none, so the row layout was never seen) |
| Draft ads (`/MyArticles/DraftAds`) | | not verified (same reason) |
| Auto-repost list (`/repostari-automate`) | `counters` (count only) | added (list: not verified) |
| Repost an ad, promote, buy credits, cart, VIP subscription, packages | | impossible (payment; the package page is a sales contact form) |
| Reset the view counter of an ad | | not verified |
| Place a new ad | | not verified |
| Save or delete a favorite, follow or unfollow, delete a search, edit profile, phones, billing | | not verified |
| Ratings and reviews received (`/Account/ListMyRatingsAndReviews`) | | impossible (robots.txt disallows it, and the CLI honours robots.txt on every route) |
| Change password, change e-mail, delete the account | | impossible (confirmation to the account holder) |
| Jobs panel, CV, applicants | | out of scope |
| Loyalty wheel spin | | out of scope (a game that grants points) |

<!-- counts:start -->
Rows: 39. Done before the audit 12, added 14, not verified 7, impossible 3, out of scope 3. A row whose first status is "added" may name a write half that is not verified; counted once, by first status.
<!-- counts:end -->
