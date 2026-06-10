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

    // Both times must be present and departure must be after arrival
    if (arrivedMins !== null && departedMins !== null && departedMins > arrivedMins) {
        const total = departedMins - arrivedMins - lunch;
        if (total > 0) {
            const hours = Math.floor(total / 60);
            const mins = total % 60;
            totalCell.textContent = `${hours}h ${String(mins).padStart(2, '0')}m`;
        } else {
            // Lunch duration exceeds or equals working time
            totalCell.textContent = '---';
        }
    } else {
        totalCell.textContent = '---';
    }
}

// Initialise flatpickr with onChange callback on all time inputs
flatpickr(".timepicker", {
    enableTime: true,
    noCalendar: true,
    dateFormat: "H:i",
    time_24hr: true,
    minuteIncrement: 15,
    onChange: function(selectedDates, dateStr, instance) {
        // instance.input is the original hidden input flatpickr wraps
        const row = instance.input.closest('tr');
        updateTotalHours(row);
    }
});

// Lunch input is a plain number field — use native change event
document.querySelectorAll('input[name^="lunch_"]').forEach(input => {
    input.addEventListener('input', function () {
        const row = this.closest('tr');
        updateTotalHours(row);
    });
});