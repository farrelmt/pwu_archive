const form = document.getElementById('letterSignatureForm');
const canvas = document.getElementById('letterSignatureCanvas');
const context = canvas.getContext('2d');
const image = document.getElementById('letterPageImage');
const sheet = document.getElementById('letterSheet');
const previous = document.getElementById('previousLetterPage');
const next = document.getElementById('nextLetterPage');
const pen = document.getElementById('letterPen');
const clear = document.getElementById('clearLetterSignature');
const submit = document.getElementById('submitLetterSignature');
const counter = document.getElementById('letterPageCounter');
const status = document.getElementById('letterPageStatus');
const pageCount = Number(form.dataset.pages);

let page = 1;
let ready = false;
let penEnabled = false;
let strokes = [];
let points = 0;
let pointer = null;

function updateButtons() {
    previous.disabled = page <= 1;
    next.disabled = page >= pageCount;
    pen.disabled = !ready;
    clear.disabled = strokes.length === 0;
    submit.disabled = !ready || !strokes.some(stroke => stroke.length > 1);
    pen.setAttribute('aria-pressed', String(penEnabled));
    canvas.classList.toggle('pen-enabled', penEnabled);
}

function redraw() {
    context.clearRect(0, 0, canvas.width, canvas.height);
    context.strokeStyle = '#0f1f42';
    context.lineWidth = Math.min(canvas.width, canvas.height) * 0.004;
    context.lineCap = 'round';
    context.lineJoin = 'round';
    for (const stroke of strokes) {
        context.beginPath();
        const [[x, y], ...rest] = stroke;
        context.moveTo(x * canvas.width, y * canvas.height);
        for (const [nextX, nextY] of rest) context.lineTo(nextX * canvas.width, nextY * canvas.height);
        context.stroke();
    }
}

function loadPage(number) {
    page = number;
    ready = false;
    penEnabled = false;
    strokes = [];
    points = 0;
    pointer = null;
    sheet.hidden = true;
    counter.textContent = `Halaman ${page} dari ${pageCount}`;
    status.textContent = 'Memuat halaman…';
    image.src = form.dataset.firstPage.replace(/1\/$/, `${page}/`);
    updateButtons();
}

function navigate(number) {
    if (strokes.length && !window.confirm('Pindah halaman dan hapus tanda tangan yang sedang dibuat?')) return;
    loadPage(number);
}

function pointFrom(event) {
    const bounds = canvas.getBoundingClientRect();
    return [
        +(Math.min(1, Math.max(0, (event.clientX - bounds.left) / bounds.width))).toFixed(5),
        +(Math.min(1, Math.max(0, (event.clientY - bounds.top) / bounds.height))).toFixed(5),
    ];
}

image.addEventListener('load', () => {
    canvas.width = image.naturalWidth;
    canvas.height = image.naturalHeight;
    sheet.hidden = false;
    ready = true;
    status.textContent = '';
    updateButtons();
});
image.addEventListener('error', () => {
    status.textContent = 'Halaman surat gagal dimuat.';
});
previous.addEventListener('click', () => navigate(page - 1));
next.addEventListener('click', () => navigate(page + 1));
pen.addEventListener('click', () => {
    penEnabled = !penEnabled;
    updateButtons();
});
clear.addEventListener('click', () => {
    strokes = [];
    points = 0;
    redraw();
    updateButtons();
});
canvas.addEventListener('pointerdown', event => {
    if (!penEnabled || pointer !== null || event.button !== 0 || strokes.length >= 100 || points >= 3999) return;
    pointer = event.pointerId;
    canvas.setPointerCapture(pointer);
    strokes.push([pointFrom(event)]);
    points += 1;
});
canvas.addEventListener('pointermove', event => {
    if (pointer !== event.pointerId || points >= 4000) return;
    const point = pointFrom(event);
    const stroke = strokes.at(-1);
    const [x, y] = stroke.at(-1);
    if (x === point[0] && y === point[1]) return;
    stroke.push(point);
    points += 1;
    redraw();
});
for (const eventName of ['pointerup', 'pointercancel', 'lostpointercapture']) {
    canvas.addEventListener(eventName, event => {
        if (pointer !== event.pointerId) return;
        pointer = null;
        if (strokes.at(-1).length === 1) {
            strokes.pop();
            points -= 1;
        }
        updateButtons();
    });
}
form.addEventListener('submit', event => {
    if (submit.disabled || !window.confirm('Simpan tanda tangan dan kirim surat kepada Sekretaris?')) {
        event.preventDefault();
        return;
    }
    form.elements.page.value = page;
    form.elements.strokes.value = JSON.stringify(strokes);
    submit.disabled = true;
});

loadPage(1);
