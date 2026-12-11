const address = document.getElementById('address');
const feedback = document.getElementById('feedback');
const feed = new URL(location.pathname, location.origin);
feed.protocol = 'http:';
if (address.dataset.publicPort) feed.port = address.dataset.publicPort;
address.value = feed.href;
address.addEventListener('click', () => address.select());
const softwareList = document.querySelector('.software-list');
const softwareCards = [...softwareList.querySelectorAll('article[data-kind]')];
softwareList.querySelectorAll('.software-icon img').forEach((icon) => {
  icon.addEventListener('error', () => icon.remove(), { once: true });
  if (icon.complete && !icon.naturalWidth) icon.remove();
});
if (softwareCards.length) {
  const search = document.getElementById('software-search');
  const kinds = [...document.querySelectorAll('.library-kinds button')];
  let selectedKind = '';
  const count = document.getElementById('library-count');
  const noResults = document.getElementById('library-no-results');
  const entries = softwareCards.map((card) => ({
    card,
    text: [...card.querySelectorAll('h3, p, option')].map((node) => node.textContent).join(' ').toLowerCase(),
  }));
  function filterSoftware() {
    const query = search.value.trim().toLowerCase();
    let visible = 0;
    for (const { card, text } of entries) {
      const matchesKind = !selectedKind || card.dataset.platforms.split(',').includes(selectedKind);
      card.hidden = !text.includes(query) || !matchesKind;
      if (!card.hidden) visible += 1;
    }
    count.textContent = `${visible} / ${entries.length} 款`;
    softwareList.hidden = visible === 0;
    noResults.hidden = visible !== 0;
  }
  function updateVersion(card, option) {
    const download = card.querySelector('.software-download');
    const platform = card.querySelector('.software-kind');
    download.href = option.dataset.href;
    download.textContent = option.dataset.label;
    if (option.dataset.target === 'true') download.target = '_blank';
    else download.removeAttribute('target');
    card.dataset.platform = option.dataset.platform;
    card.dataset.kind = option.dataset.kind;
    platform.textContent = option.dataset.platformLabel;
    const icon = card.querySelector('.software-icon');
    let image = icon.querySelector('.software-product-icon');
    if (option.dataset.icon) {
      if (!image) {
        image = document.createElement('img');
        image.className = 'software-product-icon';
        image.alt = '';
        image.width = 64;
        image.height = 64;
        image.loading = 'lazy';
        image.addEventListener('error', () => image.remove(), { once: true });
        icon.append(image);
      }
      image.src = option.dataset.icon;
    } else if (image) image.remove();
  }
  softwareList.addEventListener('change', (event) => {
    if (!event.target.matches('.software-version')) return;
    updateVersion(event.target.closest('article'), event.target.selectedOptions[0]);
  });
  search.addEventListener('input', filterSoftware);
  for (const button of kinds) {
    button.addEventListener('click', () => {
      selectedKind = button.dataset.kind;
      for (const option of kinds) option.setAttribute('aria-pressed', String(option === button));
      filterSoftware();
    });
  }
  filterSoftware();
  document.getElementById('library-filters').hidden = false;
}
document.getElementById('copy').addEventListener('click', async () => {
  try {
    if (navigator.clipboard) await navigator.clipboard.writeText(address.value);
    else {
      address.select();
      if (!document.execCommand('copy')) throw new Error('Copy unavailable');
    }
    feedback.textContent = '已复制，可粘贴到 TVBox。';
  } catch {
    address.select();
    feedback.textContent = '请手动复制已选中的地址。';
  }
});
