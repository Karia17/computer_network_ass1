const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

test('direct sends the discovered endpoint and accepts the canonical ACK ID', async () => {
  const requests = [];
  const window = {
    fetch: async (route, options) => {
      requests.push([route, options]);
      return new Response(JSON.stringify({ status: 'sent', message_id: 'ack-1' }));
    }
  };
  const source = fs.readFileSync(path.join(__dirname, '../../static/js/api.js'), 'utf8');
  const api = vm.runInNewContext(source + '\nAPI', {
    window, AbortController, setTimeout, clearTimeout
  });
  api.expectPeer('alice');
  const id = await api.sendDirect({ ip: '192.0.2.5', port: 9001 }, 'Gửi 🛰️');
  assert.equal(id, 'ack-1');
  assert.equal(requests.length, 1);
  const [[route, options]] = requests;
  assert.equal(route, '/send-peer/');
  assert.equal(options.method, 'POST');
  assert.equal(options.headers['X-Chat-Peer-ID'], 'alice');
  assert.deepEqual(JSON.parse(options.body), {
    target_ip: '192.0.2.5', target_port: 9001, content: 'Gửi 🛰️'
  });
});
