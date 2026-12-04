"use strict";

const screen = document.querySelector("#screen");
const statusLine = document.querySelector("#status");
const errorLine = document.querySelector("#error");
const currency = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });
let sessionId;
let interruptId;

// The inspiration board. An X takes effect here at once and is sent with the next message.
const boardPanel = document.querySelector("#board");
const BOARD_SIZE = 6;
const removedImages = new Set();
let boardImages = [];

function renderBoard() {
  boardPanel.hidden = false;
  const grid = element("div", "", { class: "board" });
  for (const photo of boardImages) grid.append(boardPhoto(photo));
  for (let open = boardImages.length; open < BOARD_SIZE; open += 1) grid.append(element("div", "", { class: "spot" }));
  boardPanel.replaceChildren(element("h2", "Inspiration"), grid);
}

function boardPhoto(photo) {
  const tile = element("figure", "", { class: "spot filled" });
  const description = photo.summary || photo.caption || "Style inspiration";
  const picture = image(photo.image_url, description, "");
  const link = /^https?:\/\//i.test(photo.source_url)
    ? element("a", "", { href: photo.source_url, target: "_blank", rel: "noopener noreferrer", title: description })
    : element("div");
  if (picture) {
    picture.addEventListener("error", () => {
      if (/^https?:\/\//i.test(photo.thumbnail_url || "") && picture.src !== photo.thumbnail_url) picture.src = photo.thumbnail_url;
      else link.replaceChildren(element("span", "Photo unavailable", { class: "note" }));
    });
    link.append(picture);
  }
  const remove = element("button", "×", { type: "button", class: "remove", "aria-label": "Remove photo: " + description });
  remove.addEventListener("click", () => {
    removedImages.add(photo.image_url);
    boardImages = boardImages.filter(other => other.image_url !== photo.image_url);
    renderBoard();
  });
  tile.append(link, remove);
  return tile;
}

function addToBoard(photo) {
  if (removedImages.has(photo.image_url) || boardImages.some(other => other.image_url === photo.image_url)) return;
  boardImages.push(photo);
  renderBoard();
}

function element(tag, text = "", attributes = {}) {
  const node = document.createElement(tag);
  node.textContent = text;
  for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, value);
  return node;
}

function labelled(label, input) {
  const wrapper = element("label", label);
  wrapper.append(input);
  return wrapper;
}

function button(text, action, secondary = false) {
  const control = element("button", text, { type: "button", class: secondary ? "secondary" : "" });
  control.addEventListener("click", action);
  return control;
}

function heading(text, note) {
  screen.replaceChildren(element("h1", text));
  if (note) screen.append(element("p", note));
}

function select(choices, initial) {
  const input = element("select", "", { required: "" });
  for (const [value, label] of choices) input.append(element("option", label, { value }));
  input.value = initial;
  return input;
}

function image(url, description, className = "media") {
  if (!/^(https?:\/\/|data:image\/(?:png|jpeg|webp|gif);base64,)/i.test(url || "")) return null;
  return element("img", "", { src: url, alt: description, class: className, referrerpolicy: "no-referrer" });
}

function card(title, description, url) {
  const container = element("article", "", { class: "card" });
  const media = image(url, title);
  const body = element("div", "", { class: "card-body" });
  if (media) container.append(media);
  container.append(body);
  body.append(element("h2", title));
  if (description) body.append(element("p", description));
  return { container, body };
}

function productPhotos(product) {
  const gallery = element("div", "", { class: "gallery" });
  const missing = element("p", "Photo unavailable", { class: "no-photo" });
  const photos = product.image_urls.map((url, index) =>
    image(url, product.name + " photo " + (index + 1), "media product")).filter(Boolean);
  for (const photo of photos) {
    photo.addEventListener("error", () => {
      photo.remove();
      if (!gallery.children.length) gallery.append(missing);
    });
    gallery.append(photo);
  }
  if (!photos.length) gallery.append(missing);
  if (photos.length > 1) {
    gallery.setAttribute("tabindex", "0");
    gallery.setAttribute("role", "group");
    gallery.setAttribute("aria-label", product.name + " photos, scroll for more");
  }
  return gallery;
}

function formControls(form, children) {
  const actions = element("div", "", { class: "actions" });
  actions.append(...children);
  form.append(actions);
}

function readImage(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(new Error("One of the photos could not be read."));
    reader.readAsDataURL(file);
  });
}

function renderIntake() {
  sessionId = null;
  interruptId = null;
  boardImages = [];
  removedImages.clear();
  boardPanel.hidden = true;
  statusLine.textContent = "";
  errorLine.textContent = "";
  heading("What are you looking for?", "Tell the curator about your style and what you want to buy.");
  const form = element("form");
  const text = element("textarea", "", { rows: 4, "aria-label": "Message",
    placeholder: "I like olive workwear and relaxed layers. Find me a top and a jacket in size M under $120." });
  const photos = element("input", "", { type: "file", multiple: "", accept: "image/png,image/jpeg,image/webp,image/gif" });
  form.append(text, labelled("Attach photos (optional)", photos));
  formControls(form, [element("button", "Send", { type: "submit" })]);
  text.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); form.requestSubmit(); }
  });
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    errorLine.textContent = "";
    const message = text.value.trim() || null;
    const files = [...photos.files];
    if (!message && !files.length) {
      errorLine.textContent = "Write a message or attach a photo.";
      return;
    }
    if (files.some(file => !["image/png", "image/jpeg", "image/webp", "image/gif"].includes(file.type))) {
      errorLine.textContent = "Choose PNG, JPEG, WebP, or GIF photos.";
      return;
    }
    if (files.reduce((total, file) => total + file.size, 0) > 7 * 1024 * 1024) {
      errorLine.textContent = "Choose photos totaling 7 MB or less.";
      return;
    }
    if (message) addBubble("user", message);
    try {
      await request("/api/start", { inspiration_text: message, inspiration_images: await Promise.all(files.map(readImage)) });
    } catch (error) {
      errorLine.textContent = error.message;
    }
  });
  screen.append(statusLine, errorLine, form);
}

function cartGrid(cart, onRemove = null) {
  const grid = element("div", "", { class: "grid" });
  for (const { product, size } of cart) {
    const details = product.retailer + " · " + (Object.values(product.selected).join(" / ") || size || "size not set") + " · " + currency.format(product.price);
    const { container, body } = card(product.name, details);
    container.prepend(productPhotos(product));
    if (product.description) body.append(element("p", product.description, { class: "note cart-description" }));
    if (/^https?:\/\//i.test(product.product_url)) body.append(element("a", "View at " + product.retailer,
      { href: product.product_url, target: "_blank", rel: "noopener" }));
    if (onRemove) {
      const remove = button("Remove", () => onRemove(product.id), true);
      remove.setAttribute("aria-label", "Remove " + product.name + " from cart");
      body.append(remove);
    }
    grid.append(container);
  }
  if (!cart.length) grid.append(element("p", "Your cart is empty."));
  return { grid };
}

let cartBudget = null;

function totalText(total) {
  return "Cart total " + currency.format(total) + (cartBudget ? " of " + currency.format(cartBudget) : "") +
    ", before shipping and tax";
}

// While shopping, items appear as the Critic approves them. Remove buttons return when the trip ends.
function showCart(cart, total) {
  const section = screen.querySelector(".cart");
  if (!section) return;
  section.querySelector(".grid").replaceWith(cartGrid(cart).grid);
  section.querySelector(".total").textContent = totalText(total);
}

function renderPrompt(prompt) {
  if (prompt.kind === "finished") {
    boardPanel.hidden = true;
    heading("Session finished", prompt.message);
    screen.append(statusLine, errorLine, button("Start over", renderIntake));
    return;
  }
  boardImages = prompt.images.filter(photo => !removedImages.has(photo.image_url));
  renderBoard();
  heading(prompt.style_confirmed ? "Your confirmed style" : "Your style so far", prompt.taste_profile);
  const references = element("div", "", { class: "references", "aria-label": "Current style references" });
  for (const url of prompt.positive_images) {
    const thumbnail = image(url, "Current style reference", "");
    if (thumbnail) references.append(thumbnail);
  }
  if (references.children.length) screen.append(references);

  const log = element("div", "", { class: "chat", role: "log", "aria-label": "Conversation" });
  for (const { role, text } of prompt.messages) log.append(element("p", text, { class: "bubble " + role }));
  screen.append(log);

  // Chat, then the spinner and errors, then the message box, then the cart, so the box stays next to the
  // conversation however long the cart gets.
  const cart = element("section", "", { class: "cart", "aria-label": "Cart" });
  const { grid } = cartGrid(prompt.cart, async (id) => {
    const draft = text.value;
    await resume({ removed_ids: [id], removed_images: [...removedImages] });
    const messageBox = screen.querySelector("textarea");
    if (messageBox) messageBox.value = draft;
  });
  cartBudget = prompt.budget;
  cart.append(element("h2", "Cart"), grid, element("p", totalText(prompt.total), { class: "total" }));
  if (prompt.unsynced_stores.length) cart.append(element("p",
    "Not yet matched at " + prompt.unsynced_stores.join(", ") + ". It will be retried.", { class: "note" }));
  const missing = Object.entries(prompt.missing_categories);
  if (missing.length) cart.append(element("p", "Still requested · " +
    missing.map(([category, count]) => count + " " + category).join(", "), { class: "note" }));
  if (prompt.checkout) {
    const links = element("div", "", { class: "actions" });
    if (prompt.checkout.simulated) cart.append(element("p", "Checkout links are simulated.", { class: "note" }));
    for (const [retailer, url] of Object.entries(prompt.checkout.checkout_links)) {
      if (!/^(https?:\/\/|\/demo-checkout\?)/i.test(url)) continue;
      links.append(element("a", retailer + " checkout", { href: url, class: "button", target: "_blank", rel: "noopener" }));
    }
    cart.append(links);
    for (const warning of prompt.checkout.warnings) cart.append(element("p", warning, { class: "note" }));
    if (prompt.checkout.unavailable_retailers.length) cart.append(element("p",
      "Checkout failed for " + prompt.checkout.unavailable_retailers.join(", ") + ". You can retry."));
  }
  const form = element("form");
  const text = element("textarea", "", { rows: 2, placeholder: "Message your curator" });
  form.append(labelled("Message", text));
  const send = (message, confirmed = false) => {
    if (message) addBubble("user", message);
    text.value = "";
    return resume({
      style_confirmed: confirmed,
      text: message,
      removed_images: [...removedImages],
    });
  };
  formControls(form, [
    element("button", "Send", { type: "submit", class: "secondary" }),
    button("Go shopping", () => send(text.value.trim(), true)),
  ]);
  form.addEventListener("submit", (event) => { event.preventDefault(); send(text.value.trim()); });
  text.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); form.requestSubmit(); }
  });
  screen.append(statusLine, errorLine, form, cart);
}

function resume(answer) {
  return request("/api/resume", { session_id: sessionId, interrupt_id: interruptId, answer });
}

// Messages appear as they are written, before the request finishes. The chat log is redrawn from the server's
// copy when it does, so these are only previews.
function addBubble(role, text) {
  let log = screen.querySelector(".chat");
  if (!log) {
    log = element("div", "", { class: "chat", role: "log", "aria-label": "Conversation" });
    screen.insertBefore(log, statusLine.parentElement === screen ? statusLine : null);
  }
  log.append(element("p", text, { class: "bubble " + role }));
}

// A spinner with the agent that is running right now. It stays up while agents hand off to each other
// and is cleared only when the whole request has finished.
function showStatus(agent, message) {
  const spinner = document.createElement("span");
  spinner.className = "spinner";
  spinner.setAttribute("aria-hidden", "true");
  const text = document.createElement("span");
  if (agent) {
    const name = document.createElement("strong");
    name.textContent = agent;
    text.append(name, ": ");
  }
  text.append(message);
  statusLine.replaceChildren(spinner, text);
}

async function request(path, body) {
  errorLine.textContent = "";
  const controls = [...screen.querySelectorAll("button, input, select, textarea")];
  controls.forEach(control => { control.disabled = true; });
  showStatus("Curator", "Reading your message…");
  try {
    const response = await fetch(path, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
    if (!response.ok) throw new Error((await response.json()).error);
    const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
    let buffer = "";
    let finished = false;
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += value;
      let end;
      while ((end = buffer.indexOf("\n")) >= 0) {
        const event = JSON.parse(buffer.slice(0, end));
        buffer = buffer.slice(end + 1);
        if (event.type === "progress") showStatus(event.agent, event.message);
        if (event.type === "inspiration") addToBoard(event.image);
        if (event.type === "message") addBubble(event.role, event.text);
        if (event.type === "cart") showCart(event.cart, event.total);
        if (event.type === "error") throw new Error(event.error);
        if (event.type === "result") {
          sessionId = event.session_id;
          interruptId = event.interrupt_id;
          if (!event.prompt.error) for (const url of body.answer?.removed_images || []) removedImages.delete(url);
          renderPrompt(event.prompt);
          errorLine.textContent = event.prompt.error || "";
          finished = true;
        }
      }
    }
    if (!finished) throw new Error("The workflow response ended early.");
  } catch (error) {
    errorLine.textContent = error.message;
  } finally {
    statusLine.textContent = "";
    controls.forEach(control => { control.disabled = false; });
  }
}

renderIntake();
