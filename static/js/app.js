const isMock = window.TV7_USE_MOCK === true;
const identityKey = isMock ? 'tv7_mock_identity' : 'tv7_identity';

function byId(id) {
  return document.getElementById(id);
}

function tv7Page(name) {
  return `/${name}.html${isMock ? '?mock=1' : ''}`;
}

function showLoginError(message) {
  const errorBox = byId('login-error-msg');
  errorBox.textContent = message;
  errorBox.classList.toggle('visible', Boolean(message));
}

function readIdentity() {
  try {
    const user = JSON.parse(sessionStorage.getItem(identityKey));
    return textValue(user?.username) && textValue(user.peerId) ? user : null;
  } catch {
    return null;
  }
}

function forgetIdentity() {
  sessionStorage.removeItem(identityKey);
}

function initLogin(form) {
  const usernameInput = byId('username-input');
  const passwordInput = byId('password-input');
  const button = byId('login-btn');
  const buttonLabel = button.textContent;
  const reason = new URLSearchParams(window.location.search).get('reason');
  if (reason === 'session') showLoginError('Your session was rejected. Please sign in again.');
  if (reason === 'identity') showLoginError('Sign in here to open a chat session in this tab.');

  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (button.disabled) return;

    const username = usernameInput.value.trim();
    if (!username || !passwordInput.value) {
      showLoginError('Enter your username and password.');
      return;
    }
    showLoginError('');
    button.disabled = true;
    button.textContent = 'Signing in…';
    try {
      const identity = await API.login(username, passwordInput.value);
      sessionStorage.setItem(identityKey, JSON.stringify(identity));
      passwordInput.value = '';
      window.location.assign(tv7Page('chat'));
    } catch (error) {
      showLoginError(error.message);
      button.disabled = false;
      button.textContent = buttonLabel;
    }
  });
}

function goToLogin(reason) {
  forgetIdentity();
  const url = new URL(tv7Page('login'), window.location.origin);
  if (reason) url.searchParams.set('reason', reason);
  window.location.replace(url);
}

const loginForm = byId('login-form');
if (loginForm) initLogin(loginForm);
else if (byId('peer-list')) {
  // Cached identity is only for display and matching peers. Tracker requests
  // must still succeed with the browser-managed session cookie.
  const identity = readIdentity();
  if (identity) initChat(identity);
  else goToLogin('identity');
}
