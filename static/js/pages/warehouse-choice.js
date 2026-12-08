/** Подключает поиск в выпадающих списках через jQuery страницы или админки. */
(function initializeWarehouseChoices($) {
  if (!$ || !$.fn.select2) return;
  /** Настраивает списки с поиском после загрузки разметки формы. */
  function enhanceWarehouseChoices(root = document) {
    $(root).find('select[data-lookup-url], .warehouse-choice').each(function initializeChoice() {
      const select = $(this);
      if (select.hasClass('select2-hidden-accessible')) return;
      const options = {language: 'ru', width: '100%'};
      if (this.dataset.lookupUrl) {
        options.placeholder = this.dataset.placeholder;
        options.minimumInputLength = 1;
        options.ajax = {
          url: this.dataset.lookupUrl, dataType: 'json', delay: 250,
          data: params => ({q: params.term || '', page: params.page || 1}),
          processResults: data => ({
            results: this.dataset.showId ? data.results.map(item => ({...item, text: `${item.text} · ID ${item.id}`})) : data.results,
            pagination: {more: data.more},
          }),
        };
        select.on('select2:select', function updateChoicePreview(event) {
          const item = event.params.data;
          const option = this.selectedOptions[0];
          if (!option) return;
          for (const key of ['balance', 'available', 'price', 'measure']) {
            if (item[key] !== undefined) option.dataset[key] = item[key];
          }
          this.dispatchEvent(new Event('change', {bubbles: true}));
        });
      }
      select.select2(options);
    });
  }
  $(function initializeChoices() { enhanceWarehouseChoices(); });
  document.addEventListener('warehouse:line-added', event => enhanceWarehouseChoices(event.detail.row));
})(window.django?.jQuery || window.jQuery);
