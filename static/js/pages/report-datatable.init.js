/** Подключает таблицы отчётов, русскую локаль и выгрузку разрешённых для экспорта столбцов. */
const languageUrl = document.currentScript.dataset.languageUrl;

for (const table of document.querySelectorAll('.report-datatable')) {
    const serverPaginated = table.hasAttribute('data-server-paginated');
    const exportOptions = {columns: ':not(.no-export)', escapeExcelFormula: true};

    new DataTable(table, {
        autoWidth: false,
        language: {url: languageUrl},
        layout: {
            topStart: {
                buttons: [
                    {extend: 'copyHtml5', text: serverPaginated ? 'Копировать страницу' : 'Копировать', exportOptions},
                    {
                        extend: 'excelHtml5',
                        text: serverPaginated ? 'XLSX · текущая страница' : 'Excel',
                        title: table.dataset.exportTitle || document.title,
                        exportOptions,
                    },
                ],
            },
            ...(serverPaginated ? {topEnd: null, bottomStart: null, bottomEnd: null} : {}),
        },
        paging: !serverPaginated,
        info: !serverPaginated,
        ordering: !serverPaginated,
        searching: !serverPaginated,
        order: [],
        columnDefs: [
            {targets: 'th.no-export:not(.stock-sortable)', orderable: false, searchable: false},
            {targets: 'th[data-export-only]', visible: false},
        ],
    });
}
