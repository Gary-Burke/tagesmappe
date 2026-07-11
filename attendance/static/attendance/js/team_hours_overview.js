/* jshint esversion: 11 */

document.addEventListener("DOMContentLoaded", () => {
    document.querySelectorAll(".table").forEach(table => {
        let highlightedColumn = -1;

        function highlightColumn(index) {
            if (highlightedColumn === index) return;

            clearHighlight();
            highlightedColumn = index;

            table.querySelectorAll("tr").forEach(row => {
                if (row.cells[index]) {
                    row.cells[index].classList.add("column-hover");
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

        table.addEventListener("mouseover", event => {
            const cell = event.target.closest("td, th");
            if (!cell || !table.contains(cell)) return;

            highlightColumn(cell.cellIndex);
        });

        table.addEventListener("mouseleave", clearHighlight);
    });
});