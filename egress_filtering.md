
### Architecture

```
                         Internet
                            │
 ┌──────────── Proxmox host: vmbr0, public IP ──────────────────┐
 │ DNAT tcp/443 → web 10.10.0.10     DNAT udp/51820 → mgmt 10.20.0.3 │
 │ SNAT outbound ONLY for proxy 10.20.0.2                         │
 └───┬───────────────────────┬──────────────────────┬────────────┘
  vmbr2 "dmz"            vmbr3 "out"            vmbr1 "egress" (no host IP, no ports)
  10.10.0.0/24           10.20.0.0/24           192.168.0.0/24
   │                      │          │            │             │            │
 web net1              proxy net1  mgmt net1   servers net0  proxy net0   mgmt net0
 (in: 443 only)        (.2)        (.3)        (.10–.127)    (.254)       (.253)
```

| VM | Role | Reachable from | If it's owned |
|---|---|---|---|
| **egress proxy** (Apache) | MITM reverse proxy at 192.168.0.254 | servers only, never the internet | sees package traffic, but can't swap packages (hash pins). Its stolen leaf keys only cover allowed domains |
| **mgmt** | WireGuard + SSH jump host + alert/pause service | internet UDP 51820 only (WireGuard ignores unauthenticated packets) | admin of everything → guard hardest |
| servers | workloads | web: 443 via DNAT. Others: nothing | can only talk to the proxy |
| *optional* proxy B | keepalived floating IP .254 | | removes the proxy as single point of failure |
| *optional* HAProxy | SNI passthrough, only if several public services share 443 | internet | sees ciphertext only |

So you need **2 VMs** (proxy, mgmt), plus 2 optional ones. Ingress needs no VM: the host's DNAT handles it.

### Proxmox host

`/etc/network/interfaces` additions:
```
auto vmbr1
iface vmbr1 inet manual
    bridge-ports none
    bridge-stp off
    bridge-fd 0
    post-up sysctl -w net.ipv6.conf.vmbr1.disable_ipv6=1

auto vmbr2
iface vmbr2 inet static
    address 10.10.0.1/24
    bridge-ports none
    bridge-stp off
    bridge-fd 0
    post-up sysctl -w net.ipv6.conf.vmbr2.disable_ipv6=1

auto vmbr3
iface vmbr3 inet static
    address 10.20.0.1/24
    bridge-ports none
    bridge-stp off
    bridge-fd 0
    post-up sysctl -w net.ipv6.conf.vmbr3.disable_ipv6=1
    post-up echo 1 > /proc/sys/net/ipv4/ip_forward
    post-up iptables -t raw -I PREROUTING -i fwbr+ -j CT --zone 1
    post-up iptables -t nat -A POSTROUTING -s 10.20.0.2/32 -o vmbr0 -j MASQUERADE
    post-up iptables -t nat -A PREROUTING -i vmbr0 -p tcp --dport 443 -j DNAT --to 10.10.0.10:443
    post-up iptables -t nat -A PREROUTING -i vmbr0 -p udp --dport 51820 -j DNAT --to 10.20.0.3:51820
    # defense in depth (per-VM firewall is primary): no NEW connections routed out of dmz, or out of "out" except from the proxy
    post-up iptables -t mangle -A FORWARD -i vmbr2 -m conntrack --ctstate NEW -j DROP
    post-up iptables -t mangle -A FORWARD -i vmbr3 ! -s 10.20.0.2 -m conntrack --ctstate NEW -j DROP
```

`/etc/pve/firewall/cluster.fw`:
```
[OPTIONS]
enable: 1
policy_in: DROP
policy_out: ACCEPT

[ALIASES]
local_network 10.20.0.3/32    # single node. Default = your public subnet → neighbours at the host provider can reach 22/8006

[IPSET management]
10.20.0.3                     # mgmt VM
# <your current IP>           # temporary, until WireGuard works
```

**Server VM** `/etc/pve/firewall/<vmid>.fw`. Every NIC needs `firewall=1`, e.g. `net0: virtio=…,bridge=vmbr1,firewall=1`.
```
[OPTIONS]
enable: 1
policy_in: DROP
policy_out: DROP
ipfilter: 1
macfilter: 1
dhcp: 0
ndp: 0
radv: 0
log_level_out: info

[IPSET ipfilter-net0]
192.168.0.10

[RULES]
OUT ACCEPT -i net0 -dest 192.168.0.254 -p tcp -dport 80,443
IN  ACCEPT -i net0 -source 192.168.0.253 -p tcp -dport 22
```
Web VM adds a second NIC, `net1` on vmbr2. With no OUT rule on it, only replies leave.
```
[IPSET ipfilter-net1]
10.10.0.10
[RULES]
IN ACCEPT -i net1 -p tcp -dport 443
```

**Proxy VM** (same OPTIONS as the server):
```
[IPSET ipfilter-net0]
192.168.0.254
[IPSET ipfilter-net1]
10.20.0.2
[RULES]
IN  ACCEPT -i net0 -source 192.168.0.0/25 -dest 192.168.0.254 -p tcp -dport 80,443
IN  ACCEPT -i net0 -source 192.168.0.253 -dest 192.168.0.254 -p tcp -dport 22,80,443
OUT ACCEPT -i net0 -dest 192.168.0.253 -p tcp -dport 6514
OUT ACCEPT -i net1 -dest 9.9.9.9 -p udp -dport 53
OUT ACCEPT -i net1 -dest 9.9.9.9 -p tcp -dport 53
OUT DROP   -i net1 -dest 10.0.0.0/8
OUT DROP   -i net1 -dest 172.16.0.0/12
OUT DROP   -i net1 -dest 192.168.0.0/16
OUT ACCEPT -i net1 -p tcp -dport 443
```
Port 6514 carries the proxy's logs to mgmt.

**Mgmt VM** (same OPTIONS):
```
[IPSET ipfilter-net0]
192.168.0.253
[IPSET ipfilter-net1]
10.20.0.3
[RULES]
IN  ACCEPT -i net1 -p udp -dport 51820
IN  ACCEPT -i net0 -source 192.168.0.254 -p tcp -dport 6514
OUT ACCEPT -i net0 -dest 192.168.0.0/25 -p tcp -dport 22
OUT ACCEPT -i net0 -dest 192.168.0.254 -p tcp -dport 22,80,443
OUT ACCEPT -i net1 -dest 10.20.0.1 -p tcp -dport 22,8006
```

**Optional proxy B:** both proxies' ipsets must include .254, and you need a rule allowing VRRP (IP protocol 112) between them.

### Egress proxy VM

- **Not a router:** set the sysctls `net.ipv4.ip_forward=0`, `net.ipv6.conf.all.forwarding=0` and `net.ipv6.conf.all.disable_ipv6=1`, and add the nftables rule `table inet f { chain forward { type filter hook forward priority 0; policy drop; } }`.
- **Real DNS:** `resolv.conf` points to 9.9.9.9. Its `/etc/hosts` must **not** contain the spoofed entries.
- **Own apt sources over `https://`,** because the proxy may only go out on 443.
- **Apache listens on .254 only:** `Listen 192.168.0.254:80` and `Listen 192.168.0.254:443`.
- **Modules:** `a2enmod ssl proxy proxy_http macro`. Make sure `proxy_connect` and `rewrite` are **off**.
- **Logs** go to mgmt via `logger` → rsyslog → mgmt:6514.

```apache
ProxyRequests Off
ProxyPreserveHost Off
ProxyAddHeaders Off
TraceEnable Off
ServerTokens Prod
SSLProxyVerify require
SSLProxyCheckPeerName On
SSLProxyCheckPeerExpire On
SSLProxyCACertificateFile /etc/ssl/certs/ca-certificates.crt
LogFormat "%{%FT%T}t %a %>s %m %{Host}i sni=%{SSL_TLS_SNI}x %U%q" egress
CustomLog "|/usr/bin/logger -t egress -p local0.info" egress

<Macro Cert $host>
    SSLEngine on
    SSLCertificateFile    /etc/egress/certs/$host.pem
    SSLCertificateKeyFile /etc/egress/certs/$host.key
</Macro>
<Macro GetOnly $host $clients>
    ServerName $host
    SSLProxyEngine on
    AllowEncodedSlashes NoDecode
    ProxyPass / https://$host/ nocanon
    <Location />
        <RequireAll>
            Require ip $clients
            Require method GET
            Require expr "-z %{HTTP:Transfer-Encoding} && %{HTTP:Content-Length} in {'', '0'}"
        </RequireAll>
    </Location>
</Macro>

# MUST be first: catches no SNI, unknown SNI/Host, absolute-URI, CONNECT. Cert is self-signed, not from the egress CA.
<VirtualHost *:443>
    Use Cert deny.invalid
    ServerName deny.invalid
    <Location />
        Require all denied
    </Location>
</VirtualHost>
<VirtualHost *:80>
    ServerName deny.invalid
    <Location />
        Require all denied
    </Location>
</VirtualHost>

# apt: servers speak plain http, proxy upgrades to https. No cert needed.
<VirtualHost *:80>
    Use GetOnly deb.debian.org 192.168.0.0/25
</VirtualHost>
<VirtualHost *:80>
    Use GetOnly security.debian.org 192.168.0.0/25
</VirtualHost>
<VirtualHost *:80>
    Use GetOnly archive.ubuntu.com 192.168.0.0/25
</VirtualHost>
<VirtualHost *:80>
    Use GetOnly security.ubuntu.com 192.168.0.0/25
</VirtualHost>

# npm / pip
<VirtualHost *:443>
    Use Cert registry.npmjs.org
    Use GetOnly registry.npmjs.org 192.168.0.0/25
</VirtualHost>
<VirtualHost *:443>
    Use Cert pypi.org
    Use GetOnly pypi.org 192.168.0.0/25
</VirtualHost>
<VirtualHost *:443>
    Use Cert files.pythonhosted.org
    Use GetOnly files.pythonhosted.org 192.168.0.0/25
</VirtualHost>

# gitlab.com only (skip if self-hosted → use a plain firewall rule instead). Clone/fetch /yourgroup/ only, no push.
<VirtualHost *:443>
    Use Cert gitlab.com
    ServerName gitlab.com
    SSLProxyEngine on
    ProxyPass / https://gitlab.com/
    <Location />
        Require all denied
    </Location>
    <LocationMatch "^/yourgroup/[A-Za-z0-9._/-]+\.git/info/refs$">
        <RequireAll>
            Require ip 192.168.0.0/25
            Require method GET
            Require expr "%{QUERY_STRING} == 'service=git-upload-pack'"
        </RequireAll>
    </LocationMatch>
    <LocationMatch "^/yourgroup/[A-Za-z0-9._/-]+\.git/git-upload-pack$">
        <RequireAll>
            Require ip 192.168.0.0/25
            Require method POST
        </RequireAll>
    </LocationMatch>
</VirtualHost>
```

The mgmt VM also needs one vhost to send email: your mail provider's HTTPS API, POST only to the send endpoint, `Require ip 192.168.0.253`.

### Egress CA

Generate it on an **offline machine**. Only the leaf certs and keys go to the proxy.

```sh
openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -days 3650 \
  -keyout ca.key -out ca.crt -subj "/CN=egress-ca" \
  -addext "basicConstraints=critical,CA:TRUE,pathlen:0" \
  -addext "keyUsage=critical,keyCertSign,cRLSign" \
  -addext "nameConstraints=critical,permitted;DNS:registry.npmjs.org,permitted;DNS:pypi.org,permitted;DNS:files.pythonhosted.org,permitted;DNS:gitlab.com,permitted;DNS:<mail-api-host>,excluded;IP:0.0.0.0/0.0.0.0,excluded;IP:0:0:0:0:0:0:0:0/0:0:0:0:0:0:0:0"

for h in registry.npmjs.org pypi.org files.pythonhosted.org gitlab.com <mail-api-host>; do
  openssl req -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -keyout $h.key \
    -subj "/CN=$h" -addext "subjectAltName=DNS:$h" |
  openssl x509 -req -CA ca.crt -CAkey ca.key -CAcreateserial -days 825 -copy_extensions copy -out $h.pem
done
```

The `excluded;IP` entries stop the CA from signing certificates for raw IP addresses. Adding a new domain means updating the constraints, so you re-issue the CA and push the new `ca.crt` to every server.

### Mgmt VM

- **WireGuard** (`wg0`, UDP 51820) for admin laptops. SSH to servers with `ProxyJump mgmt`. Reach the Proxmox UI with `ssh -L 8006:10.20.0.1:8006 mgmt`.
- **Alert/pause service:**
  - **Inputs:** the host firewall log, polled from the API (`/nodes/<node>/firewall/log`) or forwarded by host rsyslog `imfile`, plus the Apache log via rsyslog.
  - **Firewall DROP from a server VM** = high confidence: suspend it via the API (`POST …/qemu/<vmid>/status/suspend`, which keeps RAM for forensics) and send email.
  - **Apache 403/405/421** = email only. Any SSRF bug or misconfig could trigger these, so auto-pausing on them hands attackers a free DoS.
  - **Alert-only for 1–2 weeks first,** then turn on suspend.
- **PVE token:** privilege-separated, a role with `VM.PowerMgmt` + `VM.Audit` on a pool containing **only** the server VMs, plus `Sys.Syslog` on the node for the firewall log.

### Each server

```sh
# /etc/hosts
192.168.0.254 deb.debian.org security.debian.org archive.ubuntu.com security.ubuntu.com
192.168.0.254 registry.npmjs.org pypi.org files.pythonhosted.org gitlab.com

# trust the egress CA
cp egress-ca.crt /usr/local/share/ca-certificates/ && update-ca-certificates
# /etc/environment (and Environment= in systemd units)
NODE_EXTRA_CA_CERTS=/usr/local/share/ca-certificates/egress-ca.crt
PIP_CERT=/etc/ssl/certs/ca-certificates.crt
REQUESTS_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt

npm config set audit=false --location=global      # audit = POST → denied
```

- **apt:** keep `http://` sources (the default). Change any `https://` source to `http://`.
- **Hash pinning:** use `npm ci` with a lockfile, and `pip install --require-hashes`. That's what keeps a compromised proxy from injecting packages.
- **git:** remotes look like `https://gitlab.com/yourgroup/x.git` (the `.git` suffix is required). Use read-only deploy tokens.
- **Network:**
  - Static IP and no DHCP client.
  - No `nameserver` line at all. Lookups for anything not in `/etc/hosts` then fail locally, before any packet leaves.
- **Time:** `ptp_kvm` in `/etc/modules-load.d/`, and chrony `refclock PHC /dev/ptp0 poll 2` with the pool servers removed.
- **Silence chatter** before auto-pause goes live, or you get false pauses:
  - `net.ipv6.conf.all.disable_ipv6=1`
  - disable avahi/mDNS and LLMNR

### Warnings

- **Lockout risk.** Enabling `cluster.fw` sets the host's input policy to DROP. Before enabling it, put your current IP in `management` and make sure your hosting provider's rescue/KVM console works.
- **CA key never touches the proxy or any server.** Never trust the egress CA on workstations.
- **Apache footguns:**
  - The deny vhost must load first.
  - Always use `RequireAll`. `Require ip` plus `<LimitExcept>` means "either", which lets POST through.
  - `SSLProxyVerify` defaults to `none`, so set it to `require`.
  - Never `ProxyPreserveHost On`, `ProxyRequests On`, `mod_proxy_connect`, or `%{HTTP_HOST}` in `ProxyPass`/`RewriteRule`.
- **Proxy `ip_forward=0`.** Without it, a root server sets .254 as its default gateway and walks straight past Apache. Three layers block this: server tap (destination must be .254), proxy tap (destination must be .254), and the proxy kernel. Keep all three.
- **No recursive DNS reachable from servers, ever.** Otherwise DNS tunneling is open.
- **Public mail providers and gitlab.com are shared by everyone,** so the path restrictions on those vhosts are the real control.

### Break-it tests (from a test VM in the server range)

| Attempt | Expected |
|---|---|
| `curl --resolve evil.com:443:192.168.0.254 https://evil.com/` | deny vhost |
| `curl https://registry.npmjs.org/ -H 'Host: www.reddit.com'` | 421 or 403 |
| `curl -X PUT https://registry.npmjs.org/x` | 403 |
| `printf 'CONNECT evil.com:443 HTTP/1.1\r\n\r\n' \| nc 192.168.0.254 80` | rejected |
| `curl http://1.1.1.1`, `dig @8.8.8.8 x`, `ping 1.1.1.1`, `ping6 ff02::1%eth0` | no reply, DROP logged |
| `ip route add default via 192.168.0.254`, then `curl http://1.1.1.1` | no reply |
| `ip addr add 192.168.0.11/24 dev eth0`, then `curl --interface 192.168.0.11 http://192.168.0.254/` | dropped |
| `ip link set eth0 address 02:00:00:00:00:99` | all traffic dropped |
| `arping -U -s 192.168.0.254 …` | check another server's ARP table is unchanged |
| from the web VM: `curl --interface <net1 IP> http://1.1.1.1` | dropped (replies only on dmz) |

### Still not covered

- **Webshell over inbound 443:** the attacker uses your own website as the command channel and pulls data out in HTTP responses.
- **Downloading attacker tooling** published as npm/PyPI packages (GET is allowed).
- **Tiny covert channel** via public download counters.
- **In-place damage:** ransomware, DB wipe.
- **VM escape.**

None of these configs have been tested. Run `apachectl configtest`, `pve-firewall compile` and the break-it tests before relying on them.
