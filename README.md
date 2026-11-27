# Dosy 💊

A tiny self-hosted web app for a family to answer one question: *did I take my medicine today?*

- One big "Took them!" button per person, or a checklist if they take several medicines
- Overview of the whole family's status for today
- Streaks and a five-week history calendar; tap a past day to fill it in if you forgot
- Daily web push reminders (works as an iOS/Android home-screen app)
- Flask + SQLite, no build step, no frontend framework

## Running it

```sh
cp .env.example .env              # adjust settings
cp users.example.toml users.toml  # list the people
docker compose up -d --build
```

The app is then on `http://localhost:8090` (or whatever `DOSY_PORT` says).

Server-specific additions such as Traefik labels and networks go in `docker-compose.override.yml`, which Compose merges in automatically and git ignores. For example, behind Traefik with tinyauth:

```yaml
services:
  dosy:
    ports: !reset []   # reached only through Traefik
    labels:
      - "traefik.enable=true"
      - "traefik.http.routers.dosy.rule=Host(`${DOSY_HOST}`)"
      - "traefik.http.routers.dosy.entrypoints=websecure"
      - "traefik.http.routers.dosy.tls.certresolver=myresolver"
      - "traefik.http.services.dosy.loadbalancer.server.port=8000"
      - "traefik.http.routers.dosy.middlewares=tinyauth@docker"
    networks: [traefikproxy]
networks:
  traefikproxy:
    external: true
```

Static files are baked into the image, so run `docker compose up -d --build` again after pulling changes.

## Configuration

**`.env`**: settings and anything sensitive; not committed. See `.env.example`.

| Variable | Default | Meaning |
| --- | --- | --- |
| `DOSY_PORT` | `8090` | Host port |
| `DOSY_TZ` | `Europe/Stockholm` | Time zone that decides when a new day starts |
| `DOSY_REMIND_AT` | `12:00` | When push reminders go out (until 21:00) |
| `DOSY_LOGOUT_URL` | empty | Logout page of the auth proxy; empty hides "Log out" |
| `DOSY_HOST` | none | Public domain for the proxy rule in `docker-compose.override.yml`; not read by the app |

**`users.toml`**: the people shown in the app. Edits apply without a restart. Each person needs an `id` and `name`; `emoji` and `color` are optional.

Medicines are added per person in the app itself (Edit on their page).

## Authentication

Dosy has no login of its own. Put it behind a reverse proxy with authentication, e.g. Traefik with [tinyauth](https://github.com/steveiliop56/tinyauth) as forward auth. Anyone who can reach the app can see and change everyone's data.

## Data

Everything lives in `data/`, mounted into the container:

- `dosy.db`: SQLite database
- `vapid.pem`: push notification key, created on first start. Keep it per server: replacing it breaks existing notification subscriptions.

Back up `data/dosy.db` (the app writes to it while running; copy it or use `sqlite3 dosy.db ".backup backup.db"`).

## Push reminders

Open the app from the home-screen icon (iOS 16.4+ needs this), flip the Notifications switch and pick who this phone should be reminded about. A test notification confirms it works. At `DOSY_REMIND_AT`, anyone not done yet gets one reminder per day.

Push needs HTTPS, so it only works behind your proxy, not on plain `localhost` from a phone.
