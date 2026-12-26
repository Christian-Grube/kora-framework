# Several installations, one group

Each installation is its own world: its own database, `KORA_SECRET_KEY`, sign-in, audit and address, and a name
that its dashboard shows (`installation:` in kora.yaml). They share nothing unless a gateway connects them.

* `docker-compose.yml`: one installation per Compose project, many on one server.
* `gateways/north.yaml`: one installation asks another over A2A. The other one decides what it answers.

Start two installations on one server:

    KORA_NAME=firm KORA_PORT=8081 KORA_PROJECT=/srv/kora/firm docker compose -p kora-firm up -d
    KORA_NAME=private  KORA_PORT=8082 KORA_PROJECT=/srv/kora/private  docker compose -p kora-private  up -d

Each project folder holds its own kora.yaml (with `installation: firm` and so on), roles.yaml, skills,
gateways and `.env` / `.env.gateway`. Put a reverse proxy in front that gives each its own address.

When one company of a shared installation becomes a company of its own:

    kora split --company north --name north --out /srv/kora/north --with-history

See the guide page "One group, several companies".
