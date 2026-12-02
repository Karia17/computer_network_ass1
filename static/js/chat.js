function initChat(identity) {
  const peerList = byId('peer-list');
  const channelList = byId('channel-list');
  const typeSelector = byId('msg-type-selector');
  const globalOption = typeSelector.querySelector('option[value="global"]');
  const globalName = 'Global';
  const refreshButton = byId('refresh-peers-btn');
  const logoutButton = byId('logout-btn');
  const addChannelButton = byId('add-channel-btn');
  const messageInput = byId('message-input');
  const sendButton = byId('send-btn');
  const messageContainer = byId('message-container');
  const channelModal = byId('add-channel-modal');
  const channelForm = byId('add-channel-form');
  const channelInput = byId('new-channel-name');
  const joinButton = channelForm.querySelector('button[type="submit"]');
  const lifetime = new AbortController();
  const { signal } = lifetime;

  let peers = [];
  let channels = [];
  let active = null;
  let ready = false;
  let sending = false;
  let refreshInFlight;
  const seenIds = new Set();
  const conversations = { direct: new Map(), channel: new Map(), global: new Map() };
  if (globalOption) globalOption.hidden = isMock;

  function setStatus(message, id = 'chat-status') {
    const status = byId(id);
    status.textContent = message;
    status.hidden = !message;
  }

  function handleError(error, id, checkPeerOwnership = false) {
    if (signal.aborted) return;
    if (error.status === 401 || (checkPeerOwnership && error.status === 403)) {
      lifetime.abort();
      goToLogin('session');
      return;
    }
    setStatus(error.message, id);
  }

  function element(tag, className, text) {
    const node = document.createElement(tag);
    node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function renderList(list, type, names, onlineNames = new Set()) {
    const fragment = document.createDocumentFragment();
    for (const name of names) {
      const item = element('li', 'list-item');
      item.dataset.type = type;
      item.dataset.target = name;
      item.classList.toggle('active', active?.type === type && active.name === name);

      const left = element('div', 'item-left');
      const icon = type === 'channel'
        ? element('span', 'item-icon', '#')
        : element('span', onlineNames.has(name) ? 'status-dot' : 'status-dot offline');
      if (type === 'direct') icon.title = onlineNames.has(name) ? 'Online' : 'Offline';
      left.append(icon, element('span', 'item-name', name));
      const unread = conversations[type].get(name)?.unread || 0;
      const badge = element('span', 'unread-badge', unread);
      badge.hidden = unread === 0;
      item.append(left, badge);
      fragment.append(item);
    }
    list.replaceChildren(fragment);
  }

  function renderPeers() {
    const online = new Set(peers.map(peer => peer.username));
    const visible = new Set([...online, ...conversations.direct.keys()]);
    if (active?.type === 'direct') visible.add(active.name);
    renderList(peerList, 'direct', visible, online);
  }

  function renderLists() {
    renderPeers();
    renderList(channelList, 'channel', channels.map(row => row.channel));
    if (globalOption) {
      const unread = conversations.global.get(globalName)?.unread || 0;
      globalOption.textContent = unread ? `Broadcast (Global) (${unread})` : 'Broadcast (Global)';
    }
  }

  function messageTarget(message) {
    if ((message.type === 'channel' || message.type === 'broadcast') && textValue(message.channel)) {
      return { type: 'channel', name: message.channel };
    }
    if (message.type === 'broadcast' && message.channel === null && message.receiver === 'all') {
      return { type: 'global', name: globalName };
    }
    if (message.type === 'direct' && textValue(message.receiver)) {
      const other = message.sender === identity.username ? message.receiver : message.sender;
      return { type: 'direct', name: other };
    }
    return null;
  }

  function appendMessage(message) {
    const mine = message.sender === identity.username;
    const side = mine ? 'msg-mine' : 'msg-peer';
    const direct = message.type === 'direct';
    const wrapper = element('div', `msg-wrapper ${side}`);
    wrapper.dataset.msgId = message.id;
    const meta = element('div', 'msg-meta');
    const sender = element('span', 'msg-sender', mine ? 'You' : message.sender);
    if (!mine) meta.append(sender);
    meta.append(element('span', `msg-type-badge ${direct ? 'direct' : 'broadcast'}`, direct ? 'Direct' : 'Broadcast'));
    meta.append(element('span', 'msg-time', message.time));
    if (mine) meta.append(sender);
    const bubble = element('div', `msg-bubble ${side}`);
    bubble.append(element('div', 'msg-text', message.content));
    wrapper.append(meta, bubble);
    messageContainer.append(wrapper);
  }

  function renderActiveMessages() {
    messageContainer.replaceChildren();
    const history = conversations[active.type].get(active.name)?.messages;
    if (!history?.length) {
      messageContainer.append(element('div', 'empty-chat-hint', 'No messages in this conversation yet.'));
      return;
    }
    history.forEach(appendMessage);
    messageContainer.scrollTop = messageContainer.scrollHeight;
  }

  function selectConversation(type, name) {
    if (active?.type === type && active.name === name) return;
    active = { type, name };
    const conversation = conversations[type].get(name);
    if (conversation) conversation.unread = 0;
    const direct = type === 'direct';
    byId('current-channel-icon').textContent = direct ? '@' : '#';
    byId('current-channel-title').textContent = name;
    typeSelector.value = type === 'channel' ? 'broadcast' : type;
    renderLists();
    renderActiveMessages();
    syncControls();
  }

  function syncControls() {
    addChannelButton.disabled = !ready;
    typeSelector.disabled = !ready;
    const online = active?.type === 'direct' && peers.some(peer => peer.username === active.name);
    const canSend = ready && (online || active?.type === 'channel' || active?.type === 'global');
    sendButton.disabled = !canSend || sending;
    messageInput.disabled = !canSend || sending;
    const description = byId('current-channel-desc');
    if (active?.type === 'direct') {
      description.textContent = online
        ? `Direct peer-to-peer chat with ${active.name}` : `${active.name} is offline.`;
    } else if (active?.type === 'channel') {
      description.textContent = `Channel #${active.name}`;
      if (!isMock) description.textContent += ' · Broadcast requires verified membership.';
    } else if (active?.type === 'global') {
      description.textContent = 'Broadcast to connected peers';
    }
  }

  function refreshLists() {
    if (signal.aborted) return;
    if (!refreshInFlight) {
      refreshInFlight = fetchLists().finally(() => { refreshInFlight = null; });
    }
    return refreshInFlight;
  }

  async function fetchLists() {
    refreshButton.disabled = true;
    try {
      const firstLoad = !ready;
      const discovered = await API.getPeers(signal);
      if (firstLoad) channels = await API.getChannels(signal);
      if (signal.aborted) return;
      peers = discovered.filter(peer => peer.peer_id !== identity.peerId && peer.username !== identity.username &&
        (peer.status === undefined || peer.status === 'online'));
      ready = true;
      byId('user-status-text').textContent = 'Online';
      byId('user-status-dot').classList.remove('offline');
      setStatus('', 'peer-status');
      if (!active && channels.length) {
        const first = channels.find(row => row.channel === 'general') || channels[0];
        selectConversation('channel', first.channel);
      } else {
        renderLists();
      }
      syncControls();
      if (firstLoad) {
        schedule(pollMessages, 2000, 0);
      }
    } catch (error) {
      if (!signal.aborted) {
        byId('user-status-text').textContent = 'Unavailable';
        byId('user-status-dot').classList.add('offline');
      }
      handleError(error, 'peer-status');
    } finally {
      refreshButton.disabled = false;
    }
  }

  function schedule(request, interval, initialDelay = interval) {
    let timer;
    async function tick() {
      if (signal.aborted) return;
      await request();
      if (!signal.aborted) timer = setTimeout(tick, interval);
    }
    timer = setTimeout(tick, initialDelay);
    signal.addEventListener('abort', () => clearTimeout(timer), { once: true });
  }

  async function pollMessages() {
    try {
      const snapshot = await API.getMessages(signal);
      if (signal.aborted) return;
      const nearBottom = messageContainer.scrollHeight - messageContainer.scrollTop - messageContainer.clientHeight < 48;
      const unclassifiedIds = new Set();
      let changed = false;
      for (const message of snapshot) {
        if (seenIds.has(message.id)) continue;
        const target = messageTarget(message);
        if (!target) {
          unclassifiedIds.add(message.id);
          continue;
        }
        unclassifiedIds.delete(message.id);
        const { type, name } = target;
        if (type === 'direct' && message.sender !== identity.username && message.receiver !== identity.username) continue;
        if (type === 'channel' && !channels.some(row => row.channel === name)) continue;
        seenIds.add(message.id);
        const list = conversations[type];
        if (!list.has(name)) list.set(name, { messages: [], unread: 0 });
        const conversation = list.get(name);
        conversation.messages.push(message);
        changed = true;
        if (active?.type === type && active.name === name) {
          messageContainer.querySelector('.empty-chat-hint')?.remove();
          appendMessage(message);
        } else if (message.sender !== identity.username) {
          conversation.unread += 1;
        }
      }
      if (changed) {
        renderLists();
        if (nearBottom) messageContainer.scrollTop = messageContainer.scrollHeight;
      }
      setStatus(unclassifiedIds.size ? `${unclassifiedIds.size} message(s) lack conversation details from the Peer API.` : '', 'poll-status');
    } catch (error) {
      handleError(error, 'poll-status', true);
    }
  }

  async function sendMessage() {
    const content = messageInput.value.trim();
    if (!active || !content || sendButton.disabled) return;
    const { type, name } = active;
    const peer = type === 'direct' && peers.find(row => row.username === name);

    sending = true;
    syncControls();
    setStatus('');
    let confirmed = false;
    try {
      if (type === 'direct') {
        await API.connectPeer(peer, peers, signal);
        await API.sendDirect(peer, content, signal);
        setStatus(`Direct delivery to ${name} confirmed.`);
        confirmed = true;
      } else {
        const count = type === 'global'
          ? await API.broadcastGlobal(content, signal)
          : await API.broadcast(name, content, signal);
        setStatus(count === 0 ? 'No peer acknowledged the broadcast.' : `Broadcast acknowledged by ${count} peer(s).`);
        confirmed = count > 0;
      }
      if (confirmed) messageInput.value = '';
    } catch (error) {
      handleError(error);
    } finally {
      sending = false;
      syncControls();
      if (!messageInput.disabled) messageInput.focus();
    }
  }

  function setChannelModal(open) {
    channelModal.classList.toggle('active', open);
    if (open) channelInput.focus();
  }

  async function joinChannel(event) {
    event.preventDefault();
    const channel = channelInput.value.trim().toLowerCase().replace(/\s+/g, '-');
    if (!ready || joinButton.disabled || !channel) return;
    joinButton.disabled = true;
    channelInput.disabled = true;
    setStatus('', 'join-channel-error');
    try {
      const name = await API.joinChannel(channel, signal);
      if (!channels.some(row => row.channel === name)) channels.push({ channel: name });
      channelInput.value = '';
      setChannelModal(false);
      selectConversation('channel', name);
      setStatus(`Joined #${name}.`);
    } catch (error) {
      handleError(error, 'join-channel-error');
    } finally {
      joinButton.disabled = false;
      channelInput.disabled = false;
    }
  }

  for (const list of [peerList, channelList]) {
    list.addEventListener('click', event => {
      const item = event.target.closest('.list-item');
      if (item) selectConversation(item.dataset.type, item.dataset.target);
    });
  }
  typeSelector.addEventListener('change', () => {
    if (typeSelector.value === 'global') {
      selectConversation('global', globalName);
      return;
    }
    const direct = typeSelector.value === 'direct';
    const list = direct ? peerList : channelList;
    const item = list.querySelector('.list-item');
    if (item) {
      selectConversation(item.dataset.type, item.dataset.target);
    } else {
      const activeType = active?.type;
      typeSelector.value = activeType && activeType !== 'channel' ? activeType : 'broadcast';
    }
  });
  refreshButton.addEventListener('click', refreshLists);
  sendButton.addEventListener('click', sendMessage);
  messageInput.addEventListener('keydown', event => {
    if (event.key !== 'Enter' || event.isComposing) return;
    event.preventDefault();
    sendMessage();
  });
  addChannelButton.addEventListener('click', () => setChannelModal(true));
  channelModal.addEventListener('click', event => {
    if (event.target === channelModal || event.target.closest('[data-close]')) setChannelModal(false);
  });
  channelForm.addEventListener('submit', joinChannel);

  logoutButton.addEventListener('click', async () => {
    logoutButton.disabled = true;
    try {
      if (isMock) await API.mockLogout();
      else await API.logout(signal);
      lifetime.abort();
      goToLogin();
    } catch (error) {
      if (error.status === 404 || error.status === 405) {
        setStatus('Sign-out is unavailable in the current Tracker. The server session is still active.');
      } else {
        handleError(error);
      }
    } finally {
      logoutButton.disabled = false;
    }
  });

  window.addEventListener('pagehide', () => lifetime.abort(), { once: true });
  window.addEventListener('pageshow', event => {
    if (event.persisted) window.location.reload();
  });
  byId('current-user').textContent = identity.username;
  byId('user-avatar-badge').textContent = Array.from(identity.username)[0].toUpperCase();
  API.expectPeer(identity.peerId);
  syncControls();
  refreshLists();
  schedule(refreshLists, 5000);
}
