# StreapRous - Stream-based Webapp Routing for Course CO3093/CO3094

Webapp Routing Framework with streaming-based socket HTTP server for HCMC University of Technology Course CO3093/CO3094.

## Overview
The hybrid chat application consists of one centralized Tracker and multiple Peers - which can have different IP. Each Peer runs a Backend and a Proxy server.

- Tracker port: `8000`
- Peer Backend port: `9000–9999`
- Proxy port: `8080`

The application runs on sudo Linux. 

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

Replace the default virtual hosts with the actual Peer addresses.

Example:

```nginx
host "192.168.202.22:8080" {
    proxy_pass http://192.168.202.22:9000;
}

host "192.168.0.113:8080" {
    proxy_pass http://192.168.0.113:9000;
}
```

Rules:
- `host`: the Peer IP address and Proxy port (`8080`).
- `proxy_pass`: the corresponding Peer Backend IP address and port.
- The Backend IP address and port must match those defined in `peer.conf`. Add a host block for each additional Peer.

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
sudo python3 start_backend.py --server-ip 192.168.56.102 --server-port 9000
```

- `--server-ip`: the local Peer IP address.
- `--server-port`: the Peer Backend port (`9000–9999`).

Both values must match a Peer entry in `peer.conf`.

### Run http server proxy (terminal 2)
- For default ip (0.0.0.0) and port (8080)
```bash
python3 start_proxy.py
```
- Specify ip,port of proxy (in this case is peer's IP and port 8080):
```bash
python3 start_proxy.py --server-ip 192.168.56.102 --server-port 8080
```

### Access webapp using link: 
```text
http://192.168.56.102:8080/login.html (change IP to appropriate peer IP)
```
Then login with corresponding username and password.

## License

See [LICENSE](LICENSE) — educational use only for CO3093/CO3094.