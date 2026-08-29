let authoringPluginOrigin = null;

async function mountAuthoringPlugin() {
    const frame = document.getElementById('authoring-plugin-frame');
    const status = document.getElementById('authoring-plugin-status');
    if (!frame || frame.src) return;
    try {
        const response = await fetch('/api/plugins/arena-authoring');
        const plugin = await response.json();
        if (!response.ok || !plugin.available) throw new Error('unavailable');
        authoringPluginOrigin = plugin.origin;
        frame.src = plugin.ui_url;
        frame.hidden = false;
        status.hidden = true;
    } catch (_) {
        status.textContent = '造题插件不可用，请检查 arena-authoring 服务。';
    }
}

window.addEventListener('message', event => {
    if (event.origin !== authoringPluginOrigin || event.data?.type !== 'arena-authoring:handoff') return;
    setAuthoringHandoff(event.data);
});
