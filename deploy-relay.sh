#!/bin/bash
# Installs the brawl relay (WebSocket room server) behind nginx at /ws.
set -ex
BASE=https://weiliao666.github.io/scrap-mech
grep -q 'default.d/\*.conf' /etc/nginx/nginx.conf
command -v python3 >/dev/null || yum install -y python3
curl -fsSL $BASE/relay.py -o /tmp/relay.py
echo "de0fb0cc520800ecabc6980dab24307b14fb88a4894900b0bc7e8548330e0187  /tmp/relay.py" | sha256sum -c
curl -fsSL $BASE/brawl.html -o /tmp/b.html
echo "d2b68c8848266ca61d25b86e4cc83a2513cbdc9af69f382698f7a95d4fd2ffda  /tmp/b.html" | sha256sum -c
mkdir -p /opt/brawl
install -m 644 /tmp/relay.py /opt/brawl/relay.py
cat > /etc/systemd/system/brawl-relay.service <<'EOF'
[Unit]
Description=Brawl game room relay
After=network.target

[Service]
ExecStart=/usr/bin/python3 /opt/brawl/relay.py 8770
User=nobody
Restart=always
RestartSec=2
NoNewPrivileges=true

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable brawl-relay
systemctl restart brawl-relay
cat > /etc/nginx/default.d/brawl-ws.conf <<'EOF'
location /ws {
    proxy_pass http://127.0.0.1:8770;
    proxy_http_version 1.1;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
    proxy_set_header Host $host;
    proxy_read_timeout 120s;
}
EOF
nginx -t || { rm -f /etc/nginx/default.d/brawl-ws.conf; exit 1; }
systemctl reload nginx
install -m 644 /tmp/b.html /usr/share/nginx/html/brawl.html
sleep 1
systemctl is-active brawl-relay
