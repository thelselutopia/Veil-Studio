window.VeilStudioPlugins.registerToolbarAction({
  id: 'flow-bridge-export',
  label: 'Export frame',
  target: 'dailies',
  match: item => item.kind === 'image',
  async onClick(ctx) {
    const item = ctx.item ?? ctx.file ?? ctx;
    if (!item.id) return window.alert('Select a daily first.');
    const value = window.prompt('Storyboard prompt');
    if (!value?.trim() || !window.confirm('Send ' + item.name + ' to the configured service?')) return;
    try {
      const response = await fetch('../api/plugins/flow-bridge/export', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({file_id: item.id, prompt: value.trim()}),
      });
      if (response.ok && (await response.json()).ok) return window.alert('Export complete.');
    } catch {
      // Never display remote diagnostics.
    }
    window.alert('Export failed. Check the file, bridge configuration and service.');
  },
});
