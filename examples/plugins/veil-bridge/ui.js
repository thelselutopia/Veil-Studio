window.VeilStudioPlugins.registerToolbarAction({
  id: 'veil-bridge-export',
  label: 'Send to Foundry',
  target: 'dailies',
  match: item => ['image', 'video'].includes(item.kind),
  async onClick(ctx) {
    const item = ctx.item ?? ctx.file ?? ctx;
    if (!item.id) return window.alert('Select a daily first.');
    const value = window.prompt('Asset kind (battlemap, backdrop or cutscene)');
    if (!value?.trim() || !window.confirm('Send ' + item.name + ' to the configured service?')) return;
    try {
      const response = await fetch('../api/plugins/veil-bridge/export', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({file_id: item.id, kind: value.trim()}),
      });
      if (response.ok && (await response.json()).ok) return window.alert('Export complete.');
    } catch {
      // Never display remote diagnostics.
    }
    window.alert('Export failed. Check the file, bridge configuration and service.');
  },
});
