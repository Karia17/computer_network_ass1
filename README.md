# StreapRous - Stream-based Webapp Routing for Course CO3093/CO3094

Webapp Routing Framework with streaming-based socket HTTP server for HCMC University of Technology Course CO3093/CO3094.

## Overview
The hybrid chat application consists of one centralized Tracker and multiple Peers - which can have different IP. Each Peer runs a Backend. The Proxy routes each browser session to its Peer.

- Tracker port: `8000`
- Peer Backend port: `9000–9999`
- Proxy port: `8080`

Run the Tracker and Peer Backends on Linux with Python 3.12, `iptables`, and `sudo` for raw socket access. The Proxy runs without `sudo`.

## Configuration

### Configure `config/peer.conf`

Specify the Tracker address and the IP address, port, and credentials of each Peer.

Example:

```ini
[tracker]
url = http://192.168.202.22:8000

[peer1]
ip = 192.168.202.22
port = 9000
username = user1
password = pass1

[peer2]
ip = 192.168.0.113
port = 9000
username = user2
password = pass2
```

Rules:
- `url`: the actual Tracker IP address with port `8000`.
- `ip`: the actual IPv4 address of the Peer.
- `port`: the Peer Backend port (`9000–9999`).
- `username` and `password`: credentials defined in `hybrid_chat/tracker_api.py`.

Each Peer must have a unique username and IP-port combination.

### Configure `config/proxy.conf`

Configure a virtual host for each Proxy address you plan to use. Its upstream is the Tracker.

Example:

```nginx
host "192.168.202.22:8080" {
    proxy_pass http://192.168.202.22:8000;
}

host "192.168.0.113:8080" {
    proxy_pass http://192.168.202.22:8000;
}
```

Rules:
- `host`: the address and port the browser uses to reach the Proxy.
- `proxy_pass`: the Tracker URL from `peer.conf`. Use exactly one Tracker upstream per chat host.

## For tracker (Start tracker before starting any Peer)
### Run webapp Streaprous
```bash
sudo python3 start_sampleapp.py --server-ip 192.168.202.22 --server-port 8000
```
Only 1 Tracker is required.

## For each peer

- `server-ip`: ip of peer
- `server-port`: port of peer (9000 <= port <= 9999)
- setup configuration files

### Run http server backend (terminal 1)
```bash
sudo python3 start_backend.py --server-ip 192.168.202.22 --server-port 9000
```

- `--server-ip`: the local Peer IP address.
- `--server-port`: the Peer Backend port (`9000–9999`).

Both values must match a Peer entry in `peer.conf`. Repeat for each Peer and wait for `Tracker registration succeeded` before signing in.

### Run http server proxy (terminal 2)
The Proxy defaults to `127.0.0.1:8080`. For Hybrid Chat, bind it to the lab IP and enable the configured chat host. Add one `--peer-ip` for each distinct Peer IP address.

```bash
python3 start_proxy.py --server-ip 192.168.202.22 --server-port 8080 \
    --chat-host 192.168.202.22:8080 \
    --peer-ip 192.168.202.22 --peer-ip 192.168.0.113
```

### Access webapp using link:
```text
http://192.168.202.22:8080/login.html
```
Then login with the username and password of a running Peer. Use separate browser profiles when testing multiple users.

## License

See [LICENSE](LICENSE) — educational use only for CO3093/CO3094.
