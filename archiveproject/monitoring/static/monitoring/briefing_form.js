(() => {
    function isoDate(value) {
        const match = /^(\d{1,2})\/(\d{1,2})\/(\d{4})$/.exec(value.trim());
        if (match) {
            const [, day, month, year] = match;
            return `${year}-${month.padStart(2, '0')}-${day.padStart(2, '0')}`;
        }
        return /^\d{4}-\d{2}-\d{2}$/.test(value) ? value : '';
    }

    const dayLabel = document.getElementById('briefing-day');
    const weekday = new Intl.DateTimeFormat('id-ID', { weekday: 'long', timeZone: 'UTC' });
    for (const wrapper of document.querySelectorAll('[data-briefing-date]')) {
        const field = wrapper.querySelector('input[type="text"]');
        const calendar = wrapper.querySelector('input[type="date"]');
        const openCalendar = wrapper.querySelector('[data-open-briefing-calendar]');

        if (dayLabel) {
            const updateWeekday = () => {
                const iso = field.value ? isoDate(field.value) : dayLabel.dataset.defaultDate;
                const date = new Date(`${iso}T00:00:00Z`);
                dayLabel.textContent = Number.isFinite(date.getTime()) && date.toISOString().startsWith(iso)
                    ? weekday.format(date) : '';
            };
            field.addEventListener('input', updateWeekday);
            updateWeekday();
        }

        if (typeof calendar?.showPicker === 'function') {
            openCalendar.hidden = false;
            openCalendar.addEventListener('click', () => {
                calendar.value = isoDate(field.value);
                calendar.showPicker();
            });
            calendar.addEventListener('change', () => {
                if (calendar.value) {
                    const [year, month, day] = calendar.value.split('-');
                    field.value = `${day}/${month}/${year}`;
                } else {
                    field.value = '';
                }
                field.dispatchEvent(new Event('input', { bubbles: true }));
            });
        }
    }

    const listButton = document.querySelector('[data-start-briefing-list]');
    if (listButton) {
        const notes = document.getElementById(listButton.getAttribute('aria-controls'));
        const numberPrefix = /^\d{1,6}\.[ \t]+/;
        listButton.hidden = false;

        function currentLine() {
            const start = notes.value.slice(0, notes.selectionStart).lastIndexOf('\n') + 1;
            const nextLine = notes.value.indexOf('\n', notes.selectionStart);
            const end = nextLine === -1 ? notes.value.length : nextLine;
            return { start, end, text: notes.value.slice(start, end) };
        }

        listButton.addEventListener('click', () => {
            const line = currentLine();
            if (!numberPrefix.test(line.text)) {
                notes.setRangeText('1. ', line.start, line.start, 'preserve');
                if (notes.selectionStart === line.start) {
                    notes.setSelectionRange(line.start + 3, line.start + 3);
                }
            }
            notes.focus();
        });

        notes.addEventListener('keydown', event => {
            if (event.key !== 'Enter' || event.shiftKey || event.isComposing) return;
            const line = currentLine();
            const prefix = line.text.match(numberPrefix)?.[0];
            const { selectionStart, selectionEnd } = notes;
            if (!prefix || selectionStart < line.start + prefix.length || selectionEnd > line.end) return;
            event.preventDefault();

            if (!line.text.slice(prefix.length).trim()) {
                notes.setRangeText('', line.start, line.end, 'start');
                return;
            }

            let number = Number.parseInt(prefix, 10) + 1;
            const nextPrefix = `\n${number}. `;
            const trailingItems = notes.value.slice(line.end).match(/^(?:\n\d{1,6}\.[ \t]+[^\n]*)*/)[0];
            const renumberedItems = trailingItems.replace(/\n\d{1,6}\./g, () => `\n${++number}.`);
            const replacement = nextPrefix + notes.value.slice(selectionEnd, line.end) + renumberedItems;
            notes.setRangeText(replacement, selectionStart, line.end + trailingItems.length, 'start');
            const cursor = selectionStart + nextPrefix.length;
            notes.setSelectionRange(cursor, cursor);
        });

        notes.form.addEventListener('submit', event => {
            const emptyItem = /(?:^|\n)\d{1,6}\.[ \t]+$/.exec(notes.value);
            if (!emptyItem) return;
            notes.value = notes.value.slice(0, emptyItem.index);
            if (!notes.value.trim()) {
                event.preventDefault();
                notes.reportValidity();
            }
        });
    }

    const attendance = document.getElementById('id_attendees');
    const attendanceCount = document.getElementById('briefing-attendance-count');
    const attendanceOptions = attendance?.querySelectorAll('input[type="radio"][value="participate"]');
    if (attendanceOptions?.length && attendanceCount) {
        function updateAttendanceCount() {
            const present = attendance.querySelectorAll('input[value="participate"]:checked').length;
            attendanceCount.textContent = `${present} hadir · ${attendanceOptions.length - present} tidak hadir`;
        }
        updateAttendanceCount();
        attendanceCount.hidden = false;
        attendance.addEventListener('change', updateAttendanceCount);
    }
})();
