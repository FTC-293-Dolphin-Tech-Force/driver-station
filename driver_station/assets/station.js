// Runs in every driver station window: tells the server the window is open, and sends held keys.
(() => {
    // The server stops the robot when the last window closes, which it notices by this stream ending.
    const alive = new EventSource('/station/alive');
    alive.onopen = () => document.body.classList.remove('server-gone');
    alive.onerror = () => document.body.classList.add('server-gone');

    const REPEAT_MS = 100;

    const client = crypto.randomUUID();
    const pressed = new Set();
    let sequence = 0;

    // The keys of every gamepad that is the keyboard right now.
    const drivingKeys = () => new Set(
        [...document.querySelectorAll('.keyboard-toggle.active')].flatMap((toggle) => toggle.dataset.keys.match(/\S+/g) ?? []));

    function send() {
        fetch('/station/keys', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ client, sequence: sequence++, keys: [...pressed] }),
            keepalive: true,
        }).catch(() => {});
    }

    function release() {
        if (!pressed.size) return;
        pressed.clear();
        send();
    }

    function isTyping(target) {
        return target.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName) ||
            target.closest('.dash-dropdown-content') !== null;
    }

    // Keyboard page: clicking a key button waits for the key to use instead.
    let waiting = null;
    let captured = null;

    function wait(button) {
        waiting?.classList.remove('waiting');
        waiting = button;
        waiting?.classList.add('waiting');
        if (waiting) release();
    }

    window.addEventListener('click', (event) => {
        const button = event.target.closest?.('.key-button') ?? null;
        wait(button === waiting ? null : button);
    });

    function capture(event) {
        event.preventDefault();
        event.stopPropagation();
        if (event.repeat || !event.code) return;
        const { user, input } = JSON.parse(waiting.id);
        wait(null);
        captured = event.code;
        if (event.code === 'Escape') return;
        const printed = event.shiftKey ? '' : event.key;
        window.dash_clientside.set_props('captured-key', { data: { user, input, key: event.code, printed, at: Date.now() } });
    }

    // Capturing, so that a focused button never sees Space or Enter while the keyboard drives.
    window.addEventListener('keydown', (event) => {
        if (waiting?.isConnected) return capture(event);
        if (!drivingKeys().has(event.code) || isTyping(event.target)) return;
        if (event.ctrlKey || event.altKey || event.metaKey) return;
        event.preventDefault();
        event.stopPropagation();
        if (pressed.has(event.code)) return;
        pressed.add(event.code);
        send();
    }, true);

    window.addEventListener('keyup', (event) => {
        const wasPressed = pressed.delete(event.code);
        if (!wasPressed && event.code !== captured) return;
        captured = null;
        event.preventDefault();
        event.stopPropagation();
        if (wasPressed) send();
    }, true);

    // Key releases are not reported to a window without focus.
    window.addEventListener('blur', () => { release(); wait(null); });
    document.addEventListener('visibilitychange', () => { if (document.hidden) release(); });

    setInterval(() => {
        if (!drivingKeys().size) pressed.clear();
        else if (pressed.size) send();
    }, REPEAT_MS);
})();
