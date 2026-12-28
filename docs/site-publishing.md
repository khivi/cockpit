# Publishing cockpit.khivi.com

The site is the static files in `site/`. Netlify publishes that folder and nothing else (`netlify.toml`). DNS for `khivi.com` is in Cloudflare, managed as code in the private `khivi/website` repo (`infra/cloudflare/dnsconfig.js`).

## How a deploy happens

- Every push to `main` deploys the site. Every merge also ships a release, so the site and the release move together.
- Security headers (CSP, no referrer, no framing) are set in `netlify.toml`. The CSP allows scripts, styles, fonts and images from the site only. Keep scripts in files: the CSP blocks inline `<script>` and `style=` attributes.

## One-time setup

1. **Netlify:** do this only once `netlify.toml` is on `main`. Without it, an empty publish directory serves the repo root, source included. Leave Base directory empty in the UI: Netlify looks for `netlify.toml` in it. Add new site › Import an existing project › GitHub. Install the Netlify GitHub app on `khivi/cockpit` only. Production branch: `main`. Leave the build settings empty; `netlify.toml` sets them.
2. **Netlify:** Deploy previews: set to "Don't deploy". Branch deploys: none. Domain management › Add `cockpit.khivi.com`.
3. **DNS, in `khivi/website`:** add `CNAME("cockpit", "<site-name>.netlify.app.")` to `infra/cloudflare/dnsconfig.js`, next to the `photos` record. Keep it DNS-only, with no `CF_PROXY_ON`: Netlify must see its own address to verify the domain and issue the certificate. A proxied record returns Cloudflare error 526. The record overrides the `*` wildcard. Run `./cloudflare.sh dns preview`, then `dns push`, then `verify`. Trust `verify` over `dig`: a network that intercepts port 53 can return the old wildcard answer.
4. **First deploy:** trigger a deploy from the Netlify UI, or push to `main`. Wait for Netlify's certificate.
5. **Check signed out:** `https://cockpit.khivi.com/`, a missing page (the 404), and the headers (`curl -sI https://cockpit.khivi.com/ | grep -i content-security`).
6. **Repo homepage:** `gh repo edit khivi/cockpit --homepage https://cockpit.khivi.com`.
