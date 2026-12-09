const address = document.getElementById('address');
const feedback = document.getElementById('feedback');
const feed = new URL(location.pathname, location.origin);
address.value = feed.href;
address.addEventListener('click', () => address.select());
const softwareList = document.querySelector('.software-list');
const softwareCards = [...softwareList.querySelectorAll('article[data-kind]')];
if (softwareCards.length) {
  const search = document.getElementById('software-search');
  const kind = document.getElementById('software-kind');
  const count = document.getElementById('library-count');
  const noResults = document.getElementById('library-no-results');
  const entries = softwareCards.map((card) => ({
    card,
    text: [...card.querySelectorAll('h3, p')].map((node) => node.textContent).join(' ').toLowerCase(),
  }));
  function filterSoftware() {
    const query = search.value.trim().toLowerCase();
    let visible = 0;
    for (const { card, text } of entries) {
      card.hidden = !text.includes(query) || Boolean(kind.value && card.dataset.kind !== kind.value);
      if (!card.hidden) visible += 1;
    }
    count.textContent = `${visible} / ${entries.length} 款`;
    softwareList.hidden = visible === 0;
    noResults.hidden = visible !== 0;
  }
  search.addEventListener('input', filterSoftware);
  kind.addEventListener('change', filterSoftware);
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
