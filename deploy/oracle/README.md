# Deploying CutGuard on Oracle Cloud "Always Free" ($0)

Measured needs (docs/SCALABILITY.md):
* about 2.3–2.7 GB RAM and 3.5 cores per check;
* one heavy job at a time, enforced by the guard.

The Always Free Ampere A1 allowance (2 OCPU, 12 GB since June 2026) fits: one check at a time.

## 1. Create the server (Oracle console)
1. **Compute → Instances → Create instance**, then choose:
   * **Image:** Canonical Ubuntu 22.04 (aarch64): the same Python 3.10 the tests ran on.
   * **Shape:** Ampere → **VM.Standard.A1.Flex, 2 OCPU, 12 GB memory** (shown as "Always Free-eligible").
   * **Networking:** a new virtual cloud network with a public subnet, and **Assign a public IPv4 address**.
   * **SSH keys:** "Generate a key pair for me" → **Save private key**.
2. When it shows *Running*, copy its **Public IP address**.
3. Open web traffic. On the instance's **subnet → Security list → Add ingress rules**:
   * Source `0.0.0.0/0`, TCP, destination port **80**;
   * the same rule for port **443**.

## 2. Install (Oracle Cloud Shell: the `>_` icon at the top of the console)
1. In Cloud Shell's ⚙ menu → **Upload**, upload three files:
   * the private key;
   * `deploy/cutguard-code.tar.gz`;
   * `deploy/oracle/install.sh`.
2. Then upload your **`.env`**. It holds your secrets; it is never in the package.
3. Run (replace `IP` with the public IP, and `KEY` with the private key's file name):
```
chmod 600 KEY
scp -i KEY cutguard-code.tar.gz install.sh .env ubuntu@IP:~
ssh -t -i KEY ubuntu@IP 'sudo bash install.sh cutguard-code.tar.gz .env && rm .env'
```
The last line prints the address, e.g. `https://129-146-12-34.sslip.io`.
The first run takes about 10–15 minutes: PyTorch, models and HTTPS certificate.

## 3. Update later
Run `bash deploy/make_package.sh` on the Mac, upload the new `cutguard-code.tar.gz`
and `.env`, and run the same two commands. Your data lives in Supabase/R2 and
is not touched.

## What runs on the server
* `cutguard.service`: Streamlit on 127.0.0.1:8501, restarted automatically.
  It is reachable only through Caddy.
* **Caddy:** HTTPS (Let's Encrypt), HSTS and security headers; it hides the
  server header.
* `cutguard-worker.service`: the background queue worker (one job at a time). It reads the Supabase
  service_role key from `/opt/cutguard/worker.env`, which the installer asks for with hidden input.
* `cutguard-cleanup.timer`: deletes local media copies older than 7 days.
* **Firewall:** only ports 22, 80 and 443 are open.
