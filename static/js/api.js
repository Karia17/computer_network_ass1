// Tracker and Peer requests use the app origin. The proxy must route each
// Peer request to the daemon allocated for the signed-in user.
const API_PATH = Object.freeze({
  login: '/login/',
  peers: '/get-list/',
  channels: '/channel-list/',
  join: '/add-list/',
  connect: '/connect-peer/',
  send: '/send-peer/',
  broadcast: '/broadcast-peer/',
  messages: '/messages/',
  mockLogout: '/logout/'
});

let expectedPeerId;

class ApiError extends Error {
  constructor(message, status = 0) {
    super(message);
    this.status = status;
  }
}

async function apiRequest(path, { method = 'GET', body, authorization, signal, timeout = 20000 } = {}) {
  const controller = new AbortController();
  const cancel = () => controller.abort(signal.reason);
  if (signal?.aborted) cancel();
  else signal?.addEventListener('abort', cancel, { once: true });

  const timer = setTimeout(() => controller.abort(new ApiError('The API request timed out.')), timeout);
  const headers = { Accept: 'application/json' };
  const options = { method, headers, signal: controller.signal, credentials: 'same-origin', cache: 'no-store' };
  if (authorization) headers.Authorization = authorization;
  if (expectedPeerId && path !== API_PATH.login && window.TV7_USE_MOCK !== true) {
    headers['X-Chat-Peer-ID'] = expectedPeerId;
  }
  if (body !== undefined) {
    headers['Content-Type'] = 'application/json';
    options.body = JSON.stringify(body);
  }
  try {
    const request = window.TV7_USE_MOCK === true ? window.mockFetch : window.fetch;
    let response;
    try {
      response = await request.call(window, path, options);
    } catch {
      throw new ApiError('Could not reach the API. Check your connection and try again.');
    }

    let data;
    try {
      data = await response.json();
    } catch {
      const message = response.ok ? 'The API returned invalid JSON.' : `HTTP ${response.status} from the API.`;
      throw new ApiError(message, response.status);
    }
    if (!response.ok || data?.status === 'error') {
      const message = typeof data?.message === 'string' && data.message;
      throw new ApiError(message || (response.ok ? 'The API rejected the request.' : `HTTP ${response.status} from the API.`), response.status);
    }
    return data;
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener('abort', cancel);
    if (controller.signal.aborted) throw controller.signal.reason;
  }
}

function textValue(value) {
  return typeof value === 'string' && value.trim().length > 0;
}

function validPort(port) {
  return Number.isInteger(port) && port >= 1 && port <= 65535;
}

function expectPayload(valid, name) {
  if (!valid) throw new ApiError(`The API returned an invalid ${name} response.`);
}

function normalizeMessage(row) {
  const id = row?.msg_id ?? row?.message_id;
  if (!textValue(id) || !textValue(row?.sender) || typeof row.content !== 'string') return null;
  const type = row.type === 'private' ? 'direct' : row.type;
  const match = typeof row.timestamp === 'string' && /(?:^|T)(\d{2}:\d{2}:\d{2})/.exec(row.timestamp);
  return {
    id,
    type,
    sender: row.sender,
    receiver: row.receiver,
    channel: row.channel,
    content: row.content,
    time: match ? match[1] : ''
  };
}

const API = {
  expectPeer(peerId) {
    expectedPeerId = peerId;
  },

  async login(username, password) {
    if (username.includes(':')) throw new ApiError('Usernames cannot contain a colon.');
    const bytes = new TextEncoder().encode(`${username}:${password}`);
    const authorization = 'Basic ' + btoa(Array.from(bytes, byte => String.fromCharCode(byte)).join(''));
    const data = await apiRequest(API_PATH.login, { method: 'POST', authorization });
    expectPayload(data?.status === 'success' && textValue(data.username) && textValue(data.peer_id), 'sign-in');
    return { username: data.username, peerId: data.peer_id };
  },

  async getPeers(signal) {
    const data = await apiRequest(API_PATH.peers, { signal });
    expectPayload(Array.isArray(data) && data.every(peer => textValue(peer?.peer_id) &&
      textValue(peer.username) && textValue(peer.ip) && validPort(peer.port)), 'peer list');
    return data;
  },

  async getChannels(signal) {
    const data = await apiRequest(API_PATH.channels, { signal });
    expectPayload(Array.isArray(data?.channels) && data.channels.every(row => textValue(row?.channel) &&
      Number.isInteger(row.members_count) && row.members_count >= 0), 'channel list');
    return data.channels;
  },

  async joinChannel(channel, signal) {
    const data = await apiRequest(API_PATH.join, { method: 'POST', body: { channel }, signal });
    expectPayload(data?.status === 'joined' && data.channel === channel, 'join channel');
    return data.channel;
  },

  async connectPeer(peer, directory, signal) {
    const body = { target_user: peer.username, peer_list: directory };
    const data = await apiRequest(API_PATH.connect, { method: 'POST', body, signal });
    expectPayload(data?.status === 'connected' && data.peer_id === peer.peer_id &&
      data.target_user === peer.username && data.ip === peer.ip && data.port === peer.port, 'connect peer');
  },

  async sendDirect(peer, content, signal) {
    const body = { target_ip: peer.ip, target_port: peer.port, content };
    const data = await apiRequest(API_PATH.send, { method: 'POST', body, signal });
    const id = data?.message_id ?? data?.msg_id;
    expectPayload(data?.status === 'sent' && textValue(id), 'direct send');
    return id;
  },

  async broadcast(channel, content, signal) {
    const data = await apiRequest(API_PATH.broadcast, { method: 'POST', body: { channel, content }, signal });
    expectPayload(data?.status === 'broadcasted' && Number.isInteger(data.receivers_count) &&
      data.receivers_count >= 0, 'broadcast');
    return data.receivers_count;
  },

  async getMessages(signal) {
    const data = await apiRequest(API_PATH.messages, { signal });
    expectPayload(Array.isArray(data?.messages), 'message list');
    return data.messages.map(normalizeMessage).filter(Boolean);
  },

  async mockLogout() {
    if (window.TV7_USE_MOCK !== true) throw new ApiError('The current Tracker has no sign-out endpoint.');
    const data = await apiRequest(API_PATH.mockLogout, { method: 'POST' });
    expectPayload(data?.status === 'logged_out', 'sign-out');
  }
};
