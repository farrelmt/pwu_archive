document.querySelectorAll('[data-collaborator-editor]').forEach(editor => {
    const rows = editor.querySelector('[data-collaborator-rows]');
    const template = editor.querySelector('[data-collaborator-template]');
    const count = editor.closest('details')?.querySelector('[data-collaborator-count]');
    const updateCount = () => {
        if (count) count.textContent = `${rows.children.length} orang`;
    };
    editor.querySelector('[data-add-collaborator]').addEventListener('click', () => {
        if (rows.children.length >= 20) return;
        rows.append(template.content.cloneNode(true));
        updateCount();
        rows.lastElementChild.querySelector('select').focus();
    });
    editor.addEventListener('click', event => {
        if (event.target.closest('[data-remove-collaborator]')) {
            event.target.closest('.collaborator-row').remove();
            updateCount();
        }
    });
});
