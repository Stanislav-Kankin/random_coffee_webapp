1. In GoDaddy DNS:
   - `A` record for `@` -> `94.141.161.148`
   - `CNAME` for `www` -> `blendin.club`

2. On the server, put `deploy/nginx/blendin.club.conf` into `/etc/nginx/sites-available/blendin.club`.

3. Enable the site:
   - `sudo ln -s /etc/nginx/sites-available/blendin.club /etc/nginx/sites-enabled/blendin.club`
   - `sudo nginx -t`
   - `sudo systemctl reload nginx`

4. Issue SSL:
   - `sudo apt-get update && sudo apt-get install -y certbot python3-certbot-nginx`
   - `sudo certbot --nginx -d blendin.club -d www.blendin.club`

5. Update app env:
   - `PUBLIC_BASE_URL=https://blendin.club`
   - `LINKEDIN_REDIRECT_URI=https://blendin.club/cabinet/auth/linkedin/callback`

6. Rebuild app:
   - `docker compose up -d --build`

7. Update LinkedIn OAuth redirect URL in LinkedIn Developer:
   - `https://blendin.club/cabinet/auth/linkedin/callback`
