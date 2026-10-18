async function api(method, path, body) {
  const opts = { method, headers: { "Content-Type": "application/json" } };
  if (body) opts.body = JSON.stringify(body);
  const res = await fetch(path, opts);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || `שגיאה ${res.status}`);
  return data;
}

function showOverlay(visible) {
  document.getElementById("overlay").classList.toggle("hidden", !visible);
}

async function refreshCount() {
  try {
    const { count } = await api("GET", "/api/stats/today");
    document.getElementById("today-count").textContent = count;
  } catch {}
}

async function runNumber(carNumber, name, responseEl) {
  showOverlay(true);
  responseEl.classList.add("hidden");
  responseEl.className = responseEl.className;
  try {
    const { response } = await api("POST", "/api/run", { car_number: carNumber, name: name || null });
    responseEl.textContent = response;
    responseEl.classList.remove("hidden");
    responseEl.classList.add("success");
    responseEl.classList.remove("error");
    await refreshCount();
  } catch (e) {
    responseEl.textContent = e.message;
    responseEl.classList.remove("hidden");
    responseEl.classList.add("error");
    responseEl.classList.remove("success");
  } finally {
    showOverlay(false);
  }
}

async function quickRun() {
  const input = document.getElementById("quick-number");
  const carNumber = input.value.trim();
  if (!carNumber) return;
  await runNumber(carNumber, null, document.getElementById("quick-response"));
}

document.getElementById("quick-number").addEventListener("keydown", (e) => {
  if (e.key === "Enter") quickRun();
});

async function loadSaved() {
  const list = document.getElementById("saved-list");
  list.innerHTML = "";
  let numbers;
  try { numbers = await api("GET", "/api/numbers"); }
  catch { return; }

  if (numbers.length === 0) {
    list.innerHTML = '<li style="color:var(--muted);font-size:.9rem;padding:.5rem 0">אין מספרים שמורים</li>';
    return;
  }

  for (const item of numbers) {
    const li = document.createElement("li");
    li.className = "saved-item";
    li.dataset.id = item.id;

    li.innerHTML = `
      <div class="info">
        <div class="item-name">${escHtml(item.name)}</div>
        <div class="item-num">${escHtml(item.car_number)}</div>
      </div>
      <button class="run-btn" onclick="runSaved(${item.id})">הפעל</button>
      <button class="del-btn" onclick="deleteSaved(${item.id})">✕</button>
      <div class="item-response hidden"></div>
    `;
    list.appendChild(li);
  }
}

async function runSaved(id) {
  const li = document.querySelector(`li[data-id="${id}"]`);
  if (!li) return;
  const carNumber = li.querySelector(".item-num").textContent.trim();
  const name = li.querySelector(".item-name").textContent.trim();
  const responseEl = li.querySelector(".item-response");
  await runNumber(carNumber, name, responseEl);
}

async function deleteSaved(id) {
  try {
    await api("DELETE", `/api/numbers/${id}`);
    await loadSaved();
  } catch (e) {
    alert(e.message);
  }
}

async function addNumber() {
  const nameEl = document.getElementById("add-name");
  const numEl  = document.getElementById("add-number");
  const name = nameEl.value.trim();
  const carNumber = numEl.value.trim();
  if (!name || !carNumber) return alert("יש למלא שם ומספר רכב");
  try {
    await api("POST", "/api/numbers", { name, car_number: carNumber });
    nameEl.value = "";
    numEl.value  = "";
    await loadSaved();
  } catch (e) {
    alert(e.message);
  }
}

function escHtml(str) {
  return str.replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;");
}

// init
refreshCount();
loadSaved();
