function savedLoginOptionHTML(item) {
  const email = filterEscape(item.account);
  const name = item.name || item.account;
  const initial = filterEscape(Array.from(name)[0] || "?");
  const portrait = `<span class="saved-login-portrait" aria-hidden="true">
    <span class="saved-login-avatar"><span>${initial}</span>${item.avatar ? `<img src="${filterEscape(item.avatar)}" alt="" loading="lazy">` : ""}</span>
    <span class="saved-login-check"><svg><use href="#ui-check"></use></svg></span>
  </span><span class="saved-login-name">${filterEscape(name)}</span>`;
  return `<label class="saved-login-option"><input type="checkbox" data-account="${email}">${portrait}</label>`;
}

function renderSavedLoginCard({ items, mode, selected, pending, disabled, errors, onToggle, onPassword, onSaved }) {
  const card = $("loginPanel"), grid = $("savedLoginGrid"), link = $("loginModeSwitch");
  const showingSaved = mode === "saved" && items.length > 0;
  card.dataset.loginMode = showingSaved ? "saved" : "password";
  card.classList.toggle("many-saved", items.length >= 7);
  grid.classList.toggle("hidden", !showingSaved);
  $("loginCredentials").classList.toggle("hidden", showingSaved);
  link.classList.toggle("hidden", !showingSaved && (!items.length || !onSaved));
  link.textContent = showingSaved ? "账号密码登录" : "返回账号选择";
  link.onclick = showingSaved ? () => onPassword() : onSaved;
  if (!showingSaved) return;

  // Keep focused checkboxes, loaded images and the scroll position while accounts log in.
  const markup = items.map(savedLoginOptionHTML).join("");
  if (grid._optionMarkup !== markup) {
    grid.innerHTML = markup;
    grid._optionMarkup = markup;
    for (const image of grid.querySelectorAll("img")) image.onerror = () => image.remove();
  }
  grid.dataset.count = items.length;
  for (const [index, tile] of Array.from(grid.children).entries()) {
    const item = items[index], email = item.account;
    const busy = pending?.has(email) === true;
    const error = errors?.get(email);
    const control = tile.querySelector("input");
    const name = item.name && item.name !== email ? `${item.name}（${email}）` : email;
    const note = busy ? "登录中" : error;
    tile.title = note ? `${name}，${note}` : name;
    tile.classList.toggle("has-error", Boolean(error));
    tile.setAttribute("aria-busy", String(busy));
    control.setAttribute("aria-label", tile.title);
    control.disabled = busy || Boolean(disabled);
    control.checked = selected.has(email);
  }
  grid.onchange = event => {
    const input = event.target.closest('input[type="checkbox"]');
    if (input) onToggle(input.dataset.account, input.checked);
  };
}
