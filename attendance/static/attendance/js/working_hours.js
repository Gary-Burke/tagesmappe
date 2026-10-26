/* jshint esversion: 11 */

document.addEventListener("DOMContentLoaded", function () {
    function timeToMinutes(timeStr) {
        if (!timeStr) return null;
        const [h, m] = timeStr.split(':').map(Number);
        return h * 60 + m;
    }

    function updateTotalHours(row) {
        const arrivedInput = row.querySelector('input[name^="arrived_"]');
        if (!arrivedInput) return;

        const dateStr = arrivedInput.name.replace('arrived_', '');
        const departedInput = row.querySelector(`input[name="departed_${dateStr}"]`);
        const lunchInput = row.querySelector(`input[name="lunch_${dateStr}"]`);
        const totalCell = row.querySelector('.total-hours');

        const arrivedMins = timeToMinutes(arrivedInput.value);
        const departedMins = timeToMinutes(departedInput.value);
        const lunch = parseInt(lunchInput.value) || 0;        

        if (arrivedMins !== null && departedMins !== null) {
            let total;
            // Nightshift: departure is on the next calendar day
            if (departedMins < arrivedMins) {
                total = (24 * 60) + departedMins - arrivedMins - lunch;
            } else {
                total = departedMins - arrivedMins - lunch;
            }

            if (total > 0) {
                const hours = Math.floor(total / 60);
                const mins = total % 60;
                totalCell.textContent = `${hours}H ${String(mins).padStart(2, '0')}M`;
                totalCell.dataset.minutes = total;
            } else {
                // Lunch duration meets or exceeds working time
                totalCell.textContent = '---';
                totalCell.dataset.minutes = 0;
            }

            // Highlight lunchbreak input if German labour law requirements not met
            if ((total > (6*60) && total <= (8*60) && lunch < 30) || (total > (9*60) && lunch < 45)) {
                lunchInput.classList.add("lunch-warning");
            } else {
                lunchInput.classList.remove("lunch-warning");
            }            

        } else {
            totalCell.textContent = '---';
            // A cleared time no longer counts towards the week total
            totalCell.dataset.minutes = 0;
        }

        updateWeekTotal();
        updateOverlapWarnings();
    }

    // Highlight a start time before the end of the previous day's
    // nightshift (start Mon 20:00, end Tue 08:00: Tue from 08:00), which
    // is not saved. The rows are consecutive days; the first day of the
    // week is checked against the week before when saving.
    function updateOverlapWarnings() {
        let nightshiftEnd = null;

        document.querySelectorAll('input[name^="arrived_"]').forEach(arrivedInput => {
            const dateStr = arrivedInput.name.replace('arrived_', '');
            const departedInput = document.querySelector(`input[name="departed_${dateStr}"]`);
            const arrivedMins = timeToMinutes(arrivedInput.value);
            const departedMins = timeToMinutes(departedInput.value);

            const startsTooEarly = nightshiftEnd !== null && arrivedMins !== null
                && arrivedMins < nightshiftEnd;
            arrivedInput.classList.toggle('shift-overlap-warning', startsTooEarly);
            arrivedInput.title = startsTooEarly ? overlapLabel : '';

            // Nightshift: ends on the next day, at the departure time
            const isNightshift = arrivedMins !== null && departedMins !== null
                && departedMins < arrivedMins;
            nightshiftEnd = isNightshift ? departedMins : null;
        });
    }

    function updateWeekTotal() {
        let weekMinutes = 0;

        document.querySelectorAll('.total-hours').forEach(cell => {
            weekMinutes += parseInt(cell.dataset.minutes || 0);
        });

        // Get total leave hours from data-set in template passed by view
        // Add to hours since leave will always be full hours (4 or 8 per day)
        let weekLeave = parseInt(document.getElementById("absence_total").dataset.leaveTotal);
        let weekPH = parseInt(document.getElementById("absence_total").dataset.publicHolidaysTotal);

        const hours = (Math.floor(weekMinutes / 60)) + weekLeave + weekPH;
        const minutes = weekMinutes % 60;

        // Shown in the table and, below 992px, in the save bar
        document.querySelectorAll("[data-week-total]").forEach(total => {
            total.textContent = `${hours}H ${String(minutes).padStart(2, '0')}M`;
        });
    }

    // "Jetzt" button: fills in the current time with one tap. Exact minute,
    // not rounded to minuteIncrement. "Löschen" button: empties the field;
    // saving with an empty Beginn deletes the day. The labels come from the
    // template so they are translated.
    const form = document.getElementById('working-hours-form');
    const nowLabel = form?.dataset.nowLabel || 'Jetzt';
    const clearLabel = form?.dataset.clearLabel || 'Löschen';
    const overlapLabel = form?.dataset.overlapLabel
        || 'Beginnt vor dem Ende der Nachtschicht des Vortags';

    function createButton(className, text, onClick, ariaLabel) {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = className;
        button.textContent = text;
        if (ariaLabel) {
            button.setAttribute('aria-label', ariaLabel);
            button.title = ariaLabel;
        }
        button.addEventListener('click', onClick);
        return button;
    }

    // Touch screens get the native <input type="time"> (the iOS/Android time
    // wheel); flatpickr's picker is fiddly with a thumb. Same "HH:MM" value
    // either way. The date fields keep flatpickr (see flatpickr_locale.js).
    if (window.matchMedia('(pointer: coarse)').matches) {
        document.querySelectorAll('.timepicker').forEach(input => {
            input.type = 'time';
            const row = input.closest('tr');
            input.addEventListener('input', () => updateTotalHours(row));
            input.addEventListener('change', () => updateTotalHours(row));

            if (input.disabled) return;

            input.parentElement.classList.add('text-nowrap');
            const nowButton = createButton('time-now-button', nowLabel, () => {
                const now = new Date();
                input.value = [now.getHours(), now.getMinutes()]
                    .map(n => String(n).padStart(2, '0'))
                    .join(':');
                updateTotalHours(row);
            });
            const clearButton = createButton('time-clear-button', '×', () => {
                input.value = '';
                updateTotalHours(row);
            }, clearLabel);
            const buttons = document.createElement('span');
            buttons.className = 'time-buttons';
            buttons.append(nowButton, clearButton);
            input.after(buttons);
        });
    } else {
        // Time slot selector - input
        flatpickr(".timepicker", {
            enableTime: true,
            noCalendar: true,
            dateFormat: "H:i",
            time_24hr: true,
            minuteIncrement: 15,
            onReady: function (selectedDates, dateStr, instance) {
                // "Jetzt" and "Löschen" buttons under the picker. The input
                // is read-only with flatpickr, so this is the way to empty it.
                instance.calendarContainer.append(
                    createButton('flatpickr-now-button', nowLabel, () => {
                        const now = new Date();
                        now.setSeconds(0, 0);
                        // true: fire onChange so the row total updates
                        instance.setDate(now, true);
                        instance.close();
                    }),
                    createButton('flatpickr-now-button', clearLabel, () => {
                        // Fires onChange, so the row total updates
                        instance.clear();
                        instance.close();
                    })
                );
            },
            onChange: function (selectedDates, dateStr, instance) {
                const row = instance.input.closest('tr');
                updateTotalHours(row);
            }
        });
    }

    document.querySelectorAll('input[name^="lunch_"]').forEach(input => {
        input.addEventListener('input', function () {
            const row = this.closest('tr');
            updateTotalHours(row);
        });
    });

    // Also for the saved times, so an overlap saved before is shown
    updateOverlapWarnings();


    // Date range selector - navigation
    flatpickr("#week-nav", {
        clickOpens: true,
        allowInput: false,
        dateFormat: "Y-m-d",

        locale: {
            firstDayOfWeek: 1
        },

        onChange: function (selectedDates, dateStr) {
            window.location.href = `?week=${dateStr}`;
        }
    });


    // Table col hover. Only with a mouse: on touch screens a tap left the
    // column highlighted.
    const table = document.querySelector(".table");
    if (!table || !window.matchMedia("(hover: hover)").matches) return;

    let highlightedColumn = -1;

    // Column a cell starts in. Not cellIndex: the week total label spans
    // five columns (colspan), so the total itself is cell 1 of its row.
    function columnOf(cell) {
        let column = 0;
        for (const before of cell.parentElement.cells) {
            if (before === cell) break;
            column += before.colSpan;
        }
        return column;
    }

    function highlightColumn(index) {
        if (highlightedColumn === index) return;

        clearHighlight();

        highlightedColumn = index;

        table.querySelectorAll("tr").forEach(row => {
            // Cells spanning several columns are left out
            const cell = [...row.cells].find(c => c.colSpan === 1 && columnOf(c) === index);
            if (cell) {
                cell.classList.add("column-hover");
            }
        });
    }

    function clearHighlight() {
        if (highlightedColumn === -1) return;

        table.querySelectorAll(".column-hover").forEach(cell => {
            cell.classList.remove("column-hover");
        });

        highlightedColumn = -1;
    }

    table.addEventListener("mouseover", (event) => {
        const cell = event.target.closest("td, th");
        if (!cell || !table.contains(cell)) return;

        if (cell.colSpan > 1) {
            clearHighlight();
            return;
        }

        highlightColumn(columnOf(cell));
    });

    table.addEventListener("mouseleave", clearHighlight);
});