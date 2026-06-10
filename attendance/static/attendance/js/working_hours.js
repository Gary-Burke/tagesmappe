// Recalculate total display when inputs change
document.querySelectorAll('input[type="time"], input[type="number"]').forEach(input => {
    input.addEventListener('change', function () {
        const row = this.closest('tr');
        const dateStr = row.querySelector('input[type="time"]')
            .name.replace('arrived_', '');

        const arrived = row.querySelector(`[name="arrived_${dateStr}"]`).value;
        const departed = row.querySelector(`[name="departed_${dateStr}"]`).value;
        const lunch = parseInt(row.querySelector(`[name="lunch_${dateStr}"]`).value) || 0;
        const totalCell = row.querySelector('.total-hours');

        if (arrived && departed) {
            const arrivedMins = timeToMinutes(arrived);
            const departedMins = timeToMinutes(departed);
            const total = departedMins - arrivedMins - lunch;
            const hours = Math.floor(total / 60);
            const mins = total % 60;
            totalCell.textContent = `${hours}h ${String(mins).padStart(2, '0')}m`;
        }
    });
});

function timeToMinutes(timeStr) {
    const [h, m] = timeStr.split(':').map(Number);
    return h * 60 + m;
}