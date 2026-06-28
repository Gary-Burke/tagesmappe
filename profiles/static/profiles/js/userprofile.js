/* jshint esversion: 11 */
document.addEventListener("DOMContentLoaded", function () {

    const radios = document.querySelectorAll(
        'input[name="work_weekends"]'
    );

    const yesText = document.getElementById("yes");
    const noText = document.getElementById("no");

    /**
     * Handle the work on weekends description
     */
    function updateVisibility() {
        const selected = document.querySelector(
            'input[name="work_weekends"]:checked'
        );

        if (!selected) return;

        yesText.style.display =
            selected.value === "True" ? "block" : "none";

        noText.style.display =
            selected.value === "False" ? "block" : "none";
    }

    radios.forEach(radio => {
        radio.addEventListener("change", updateVisibility);
    });

    // Show correct message on page load
    updateVisibility();

    const dataElement = document.getElementById('subdivisions-data');
    const countrySelect = document.getElementById('id_country');
    const subdivSelect = document.getElementById('id_subdivision');

    // Guard: if the fields aren't on this page, do nothing
    if (!dataElement || !countrySelect || !subdivSelect) return;

    const SUBDIVISIONS = JSON.parse(dataElement.textContent);

    /**
     * Handles the subdivisions menu - state/province
     */
    function updateSubdivisions(countryCode, selectedValue = '') {
        const subdivisions = SUBDIVISIONS[countryCode] || [];

        subdivSelect.innerHTML = '';

        if (subdivisions.length === 0) {
            const opt = document.createElement('option');
            opt.value = '';
            opt.textContent = 'Keine Untergliederungen verfügbar';
            subdivSelect.appendChild(opt);
            subdivSelect.disabled = true;
        } else {
            subdivSelect.disabled = false;

            const placeholder = document.createElement('option');
            placeholder.value = '';
            placeholder.textContent = '— Bundesland / Region auswählen —';
            subdivSelect.appendChild(placeholder);

            subdivisions.forEach(subdiv => {
                const option = document.createElement('option');
                option.value = subdiv.code;
                option.textContent = subdiv.name;
                if (subdiv.code === selectedValue) {
                    option.selected = true;
                }
                subdivSelect.appendChild(option);
            });
        }
    }

    countrySelect.addEventListener('change', function () {
        updateSubdivisions(this.value, '');
    });

    // On page load: pre-selects saved subdivision on re-render or update form
    if (countrySelect.value) {
        const preselected = subdivSelect.value; // capture BEFORE we replace options
        updateSubdivisions(countrySelect.value, preselected);
    }
});