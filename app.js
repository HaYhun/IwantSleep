// ===== 설정 =====
// 로컬 테스트: "http://127.0.0.1:8000"
// 서버를 배포한 뒤에는 배포 주소로 바꾸세요. 예: "https://sleep-balance-api.onrender.com"
const API_URL = "https://iwantsleep.onrender.com";

let signupMode = false;
let currentRecords = [];   // 화면에 표시 중인 기록 (수정 기능에서 사용)
let editingId = null;      // 수정 중인 기록 id
let analysisRequestId = 0; // 오래된 분석 응답이 최신 화면을 덮어쓰지 않게 막는 번호

const $ = (id) => document.getElementById(id);

// ===== API 공통 함수 =====
function getToken() {
  return localStorage.getItem("sb_token");
}

async function api(path, { method = "GET", body } = {}) {
  const token = getToken();
  let res;

  try {
    res = await fetch(`${API_URL}${path}`, {
      method,
      headers: {
        "Content-Type": "application/json",
        ...(token && { Authorization: `Bearer ${token}` })
      },
      body: body ? JSON.stringify(body) : undefined
    });
  } catch {
    throw new Error("서버에 연결할 수 없습니다. 서버가 켜져 있는지 확인해 주세요.");
  }

  const data = await res.json().catch(() => ({}));

  if (!res.ok) {
    // 토큰이 만료/무효이면 로그아웃 처리
    if (res.status === 401 && token) {
      logout();
    }

    const detail = Array.isArray(data.detail)
      ? "입력값을 확인해 주세요."
      : data.detail;

    throw new Error(detail || "요청에 실패했습니다.");
  }

  return data;
}

// ===== 공통 유틸 =====
function setAuthMessage(msg, ok = false) {
  $("auth-message").textContent = msg;
  $("auth-message").style.color = ok ? "#137333" : "#b42318";
}

function setRecordMessage(msg, ok = false) {
  $("record-message").textContent = msg;
  $("record-message").style.color = ok ? "#137333" : "#b42318";
}

function escapeHtml(value) {
  return String(value)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

// 로컬(한국) 시간 기준 오늘 날짜
function todayString() {
  const d = new Date();
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

// 버튼을 잠그고 글자를 바꿨다가 돌려놓는 도우미 (중복 클릭 방지)
async function withBusy(button, busyText, task) {
  const original = button.textContent;
  button.disabled = true;
  button.textContent = busyText;

  try {
    return await task();
  } finally {
    button.disabled = false;
    button.textContent = original;
  }
}

$("date").value = todayString();

// ===== 로그인 / 회원가입 =====
$("login-tab").onclick = () => {
  signupMode = false;
  $("login-tab").classList.add("active");
  $("signup-tab").classList.remove("active");
  $("auth-button").textContent = "로그인";
  setAuthMessage("");
};

$("signup-tab").onclick = () => {
  signupMode = true;
  $("signup-tab").classList.add("active");
  $("login-tab").classList.remove("active");
  $("auth-button").textContent = "회원가입";
  setAuthMessage("");
};

$("auth-form").addEventListener("submit", async (e) => {
  e.preventDefault();

  const email = $("email").value.trim();
  const password = $("password").value;

  try {
    await withBusy(
      $("auth-button"),
      signupMode ? "가입 중..." : "로그인 중...",
      async () => {
        const data = await api(
          signupMode ? "/auth/signup" : "/auth/login",
          { method: "POST", body: { email, password } }
        );

        localStorage.setItem("sb_token", data.token);
        localStorage.setItem("sb_email", data.email);

        setAuthMessage("");
        $("password").value = "";

        await showApp({ email: data.email });
      }
    );
  } catch (err) {
    setAuthMessage(err.message || "인증 중 오류가 발생했습니다.");
  }
});

function logout() {
  localStorage.removeItem("sb_token");
  localStorage.removeItem("sb_email");
  currentRecords = [];
  cancelEdit();
  showAuth();
}

$("logout-button").onclick = logout;

async function showApp(user) {
  $("auth-card").classList.add("hidden");
  $("app-card").classList.remove("hidden");
  $("user-email").textContent = user.email;
  await loadRecords();
}

function showAuth() {
  $("app-card").classList.add("hidden");
  $("auth-card").classList.remove("hidden");
}

async function initAuth() {
  if (getToken()) {
    await showApp({ email: localStorage.getItem("sb_email") || "" });
  } else {
    showAuth();
  }
}

// ===== 수면 기록 저장 / 수정 =====
function resetForm() {
  $("date").value = todayString();
  $("bedtime").value = "";
  $("wake-time").value = "";
  $("condition").value = "";
}

function startEdit(id) {
  const r = currentRecords.find((x) => x.id === id);
  if (!r) return;

  editingId = id;

  $("date").value = r.date;
  $("date").readOnly = true; // 날짜를 바꾸면 새 기록이 되므로 수정 중에는 잠금
  $("bedtime").value = r.bedtime.slice(0, 5);
  $("wake-time").value = r.wake_time.slice(0, 5);
  $("condition").value = r.condition ?? "";

  $("form-title").textContent = `${r.date} 기록 수정`;
  $("save-button").textContent = "수정 내용 저장";
  $("cancel-edit").classList.remove("hidden");

  setRecordMessage("");
  renderRecords(currentRecords);
  $("sleep-form").scrollIntoView({ behavior: "smooth", block: "center" });
}

function cancelEdit() {
  editingId = null;

  $("date").readOnly = false;
  $("form-title").textContent = "오늘의 수면 기록";
  $("save-button").textContent = "수면 기록 저장";
  $("cancel-edit").classList.add("hidden");

  resetForm();
  renderRecords(currentRecords);
}

$("cancel-edit").onclick = () => {
  setRecordMessage("");
  cancelEdit();
};

$("sleep-form").addEventListener("submit", async (e) => {
  e.preventDefault();

  if (!getToken()) {
    setRecordMessage("로그인이 필요합니다.");
    return;
  }

  const wasEditing = editingId !== null;

  try {
    await withBusy($("save-button"), "저장 중...", async () => {
      const conditionRaw = $("condition").value;

      await api("/records", {
        method: "PUT",
        body: {
          date: $("date").value,
          bedtime: $("bedtime").value,
          wake_time: $("wake-time").value,
          condition: conditionRaw === "" ? null : Number(conditionRaw)
        }
      });
    });

    if (wasEditing) {
      cancelEdit();
    }

    setRecordMessage(
      wasEditing ? "기록을 수정했습니다." : "수면 기록이 저장되었습니다.",
      true
    );

    await loadRecords();
  } catch (err) {
    setRecordMessage(err.message || "저장 중 오류가 발생했습니다.");
  }
});

// ===== 기록 불러오기 / 표시 =====
async function loadRecords() {
  try {
    currentRecords = await api("/records");
    renderRecords(currentRecords);
  } catch (error) {
    $("records-body").innerHTML =
      `<tr><td colspan="7">데이터를 불러오지 못했습니다: ${escapeHtml(error.message)}</td></tr>`;
    return;
  }

  await loadAnalysis();
}

function renderRecords(records) {
  const body = $("records-body");

  if (!records.length) {
    body.innerHTML =
      `<tr><td colspan="7">아직 기록이 없습니다.</td></tr>`;
    return;
  }

  body.innerHTML = records
    .map(
      (r) => `
      <tr class="${r.id === editingId ? "editing" : ""}">
        <td>${escapeHtml(r.date)}</td>
        <td>${escapeHtml(r.bedtime)}</td>
        <td>${escapeHtml(r.wake_time)}</td>
        <td>${Number(r.sleep_hours).toFixed(2)}h</td>
        <td>${Number(r.sleep_deficit).toFixed(2)}h</td>
        <td>${r.condition ?? "-"}</td>
        <td>
          <button class="edit" data-action="edit" data-id="${escapeHtml(r.id)}">수정</button>
          <button class="delete" data-action="delete" data-id="${escapeHtml(r.id)}">삭제</button>
        </td>
      </tr>
    `
    )
    .join("");
}

// 표 안의 수정/삭제 버튼은 한 곳에서 처리 (이벤트 위임)
$("records-body").addEventListener("click", (e) => {
  const btn = e.target.closest("button[data-action]");
  if (!btn) return;

  if (btn.dataset.action === "edit") startEdit(btn.dataset.id);
  if (btn.dataset.action === "delete") deleteRecord(btn.dataset.id, btn);
});

async function deleteRecord(id, button) {
  if (!confirm("이 기록을 삭제할까요?")) return;

  try {
    await withBusy(button, "삭제 중...", () =>
      api(`/records/${encodeURIComponent(id)}`, { method: "DELETE" })
    );

    if (id === editingId) cancelEdit();

    await loadRecords();
  } catch (err) {
    alert(err.message);
  }
}

$("refresh-button").onclick = () =>
  withBusy($("refresh-button"), "불러오는 중...", loadRecords);

// ===== 분석 (계산과 그래프는 모두 Python 서버가 담당) =====
function resetAnalysis(message) {
  ["avg-sleep", "sleep-debt", "bedtime-std", "avg-condition", "next-sleep", "score"]
    .forEach((id) => { $(id).textContent = "-"; });

  $("analysis-text").textContent = message;
  $("score-detail").textContent = "";

  $("charts-wrap").classList.add("hidden");
  $("charts-empty").classList.remove("hidden");
}

function renderAnalysis(r) {
  $("avg-sleep").textContent = `${r.average_sleep_hours.toFixed(2)}시간`;
  $("sleep-debt").textContent = `${r.sleep_debt_hours.toFixed(2)}시간`;
  $("bedtime-std").textContent = `${Math.round(r.bedtime_variation_minutes)}분`;

  $("avg-condition").textContent =
    r.average_condition === null ? "-" : `${r.average_condition.toFixed(1)} / 5`;

  $("next-sleep").textContent =
    r.next_sleep_estimate_hours === null
      ? "기록 3개 필요"
      : `${r.next_sleep_estimate_hours.toFixed(2)}시간`;

  $("score").textContent = `${Math.round(r.score)}점`;
  $("analysis-text").textContent = r.advice.join(" ");

  const names = {
    duration: "수면시간",
    debt: "부족량",
    regularity: "규칙성",
    condition: "컨디션"
  };

  const detail = Object.entries(r.score_parts)
    .map(([key, value]) => `${names[key]} ${Math.round(value)}`)
    .join(" · ");

  $("score-detail").textContent =
    `점수 구성(각 100점 만점): ${detail} / 다음 수면 추정 방법: ${r.prediction_method}`;

  $("chart-sleep").src = `data:image/png;base64,${r.charts.sleep}`;
  $("chart-bedtime").src = `data:image/png;base64,${r.charts.bedtime}`;
  $("charts-empty").classList.add("hidden");
  $("charts-wrap").classList.remove("hidden");
}

async function loadAnalysis() {
  const requestId = ++analysisRequestId;
  const card = $("analysis-card");

  card.classList.add("loading");
  $("analysis-text").textContent = "수면 데이터를 분석하고 있습니다...";

  try {
    const result = await api("/analyze");

    if (requestId !== analysisRequestId) return; // 더 최신 요청이 있으면 무시

    if (result.record_count === 0) {
      resetAnalysis(result.message || "수면 기록을 1개 이상 입력해 주세요.");
    } else {
      renderAnalysis(result);
    }
  } catch (error) {
    if (requestId !== analysisRequestId) return;
    resetAnalysis(`분석 결과를 가져오지 못했습니다: ${error.message}`);
  } finally {
    if (requestId === analysisRequestId) card.classList.remove("loading");
  }
}

initAuth();