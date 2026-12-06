(function () {
  "use strict";

  function getCookie(name) {
    const prefix = name + "=";
    const parts = document.cookie ? document.cookie.split("; ") : [];
    for (let i = 0; i < parts.length; i += 1) {
      if (parts[i].startsWith(prefix)) {
        return decodeURIComponent(parts[i].slice(prefix.length));
      }
    }
    return "";
  }

  function showToast(message, type) {
    const container = document.getElementById("toast-container");
    if (!container) return;
    const toast = document.createElement("div");
    toast.className = "toast toast-" + (type || "success");
    toast.textContent = message;
    container.appendChild(toast);
    setTimeout(function () {
      toast.remove();
    }, 5000);
  }

  async function apiFetch(url, options) {
    const opts = Object.assign({}, options || {});
    const method = (opts.method || "GET").toUpperCase();
    const headers = Object.assign({}, opts.headers || {});

    if (["POST", "PUT", "PATCH", "DELETE"].includes(method)) {
      const csrf = getCookie("csrf_token");
      if (csrf) {
        headers["X-CSRF-Token"] = csrf;
      }
    }

    opts.headers = headers;
    opts.credentials = "same-origin";

    const res = await fetch(url, opts);
    let data = {};
    const ct = res.headers.get("content-type") || "";
    if (ct.includes("application/json")) {
      data = await res.json();
    }
    if (!res.ok) {
      throw new Error(data.error || "Request failed (" + res.status + ")");
    }
    return data;
  }

  function formatDuration(ms) {
    const totalSec = Math.max(0, Math.floor(ms / 1000));
    const hrs = Math.floor(totalSec / 3600);
    const mins = Math.floor((totalSec % 3600) / 60);
    const secs = totalSec % 60;
    return [hrs, mins, secs]
      .map(function (v) {
        return String(v).padStart(2, "0");
      })
      .join(":");
  }

  // Render ISO timestamps in the user's local timezone
  document.querySelectorAll(".local-datetime").forEach(function (el) {
    const iso = el.getAttribute("data-iso");
    if (!iso) return;
    const d = new Date(iso);
    if (!Number.isNaN(d.getTime())) {
      el.textContent = d.toLocaleString();
    }
  });

  // Live countdown timers
  function initCountdowns() {
    const pills = document.querySelectorAll(".countdown-pill");
    if (!pills.length) return;

    function tick() {
      const now = Date.now();
      pills.forEach(function (el) {
        const isActive = el.getAttribute("data-is-active") === "true";
        const startMs = Date.parse(el.getAttribute("data-countdown-start") || "");
        const endMs = Date.parse(el.getAttribute("data-countdown-end") || "");

        if (!isActive || Number.isNaN(endMs)) {
          el.textContent = "Closed";
          return;
        }
        if (!Number.isNaN(startMs) && now < startMs) {
          el.textContent = "Starts in " + formatDuration(startMs - now);
          return;
        }
        if (now >= endMs) {
          el.textContent = "Closed";
          return;
        }
        el.textContent = formatDuration(endMs - now) + " left";
      });
    }

    tick();
    setInterval(tick, 1000);
  }
  initCountdowns();

  // Password show/hide toggle
  document.querySelectorAll(".js-toggle-pass").forEach(function (btn) {
    btn.addEventListener("click", function () {
      const targetId = btn.getAttribute("data-target");
      const input = document.getElementById(targetId);
      if (!input) return;
      const isHidden = input.type === "password";
      input.type = isHidden ? "text" : "password";
      btn.textContent = isHidden ? "Hide" : "Show";
    });
  });

  // Logout
  const logoutBtn = document.getElementById("logout-btn");
  if (logoutBtn) {
    logoutBtn.addEventListener("click", async function () {
      try {
        await apiFetch("/api/auth/logout", { method: "POST" });
        window.location.href = "/login";
      } catch (err) {
        showToast(err.message, "error");
      }
    });
  }

  // Login (Student & Admin)
  const loginForm = document.getElementById("login-form");
  if (loginForm) {
    loginForm.addEventListener("submit", async function (e) {
      e.preventDefault();
      const submitBtn = loginForm.querySelector("button[type='submit']");
      submitBtn.disabled = true;
      try {
        const payload = {
          email: loginForm.email.value.trim(),
          password: loginForm.password.value,
        };
        const res = await apiFetch("/api/auth/login", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        const requiredRole = loginForm.getAttribute("data-require-role");
        if (requiredRole && res.user && res.user.role !== requiredRole) {
          await apiFetch("/api/auth/logout", { method: "POST" });
          throw new Error("This login is restricted to administrators.");
        }
        showToast("Logged in! Redirecting...", "success");
        const target =
          res.user && res.user.role === "admin"
            ? "/admin"
            : loginForm.getAttribute("data-redirect") || "/dashboard";
        setTimeout(function () {
          window.location.href = target;
        }, 350);
      } catch (err) {
        showToast(err.message, "error");
        submitBtn.disabled = false;
      }
    });
  }

  // Register
  const registerForm = document.getElementById("register-form");
  if (registerForm) {
    registerForm.addEventListener("submit", async function (e) {
      e.preventDefault();
      const submitBtn = registerForm.querySelector("button[type='submit']");
      submitBtn.disabled = true;
      try {
        const payload = {
          name: registerForm.name.value.trim(),
          email: registerForm.email.value.trim(),
          phone: registerForm.phone.value.trim(),
          college: registerForm.college.value.trim(),
          password: registerForm.password.value,
        };
        await apiFetch("/api/auth/register", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        showToast("Registration complete! Redirecting...", "success");
        setTimeout(function () {
          window.location.href = "/dashboard";
        }, 400);
      } catch (err) {
        showToast(err.message, "error");
        submitBtn.disabled = false;
      }
    });
  }

  // Team dynamic member rows
  const membersList = document.getElementById("members-list");
  const addMemberBtn = document.getElementById("add-member-btn");
  if (membersList && addMemberBtn) {
    addMemberBtn.addEventListener("click", function () {
      if (membersList.querySelectorAll(".member-row").length >= 3) {
        showToast("Maximum 3 additional members allowed (4 total including leader).", "error");
        return;
      }
      const row = document.createElement("div");
      row.className = "member-row";
      row.innerHTML =
        '<input type="text" name="member_name" placeholder="Member Name" required minlength="2" maxlength="120" />' +
        '<input type="email" name="member_email" placeholder="member@college.edu" required />' +
        '<button type="button" class="btn btn-sm btn-danger remove-member-btn">Remove</button>';
      membersList.appendChild(row);
    });

    membersList.addEventListener("click", function (e) {
      if (e.target.classList.contains("remove-member-btn")) {
        e.target.closest(".member-row").remove();
      }
    });
  }

  function collectMembers() {
    if (!membersList) return [];
    const rows = membersList.querySelectorAll(".member-row");
    const out = [];
    rows.forEach(function (row) {
      const name = row.querySelector("input[name='member_name']").value.trim();
      const email = row.querySelector("input[name='member_email']").value.trim();
      if (name || email) {
        out.push({ name: name, email: email });
      }
    });
    return out;
  }

  const teamCreateForm = document.getElementById("team-create-form");
  if (teamCreateForm) {
    teamCreateForm.addEventListener("submit", async function (e) {
      e.preventDefault();
      try {
        await apiFetch("/api/team/create", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            team_name: teamCreateForm.team_name.value.trim(),
            members: collectMembers(),
          }),
        });
        showToast("Team created successfully!", "success");
        setTimeout(function () {
          window.location.reload();
        }, 450);
      } catch (err) {
        showToast(err.message, "error");
      }
    });
  }

  const teamUpdateForm = document.getElementById("team-update-form");
  if (teamUpdateForm) {
    teamUpdateForm.addEventListener("submit", async function (e) {
      e.preventDefault();
      try {
        await apiFetch("/api/team/update", {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            team_name: teamUpdateForm.team_name.value.trim(),
            members: collectMembers(),
          }),
        });
        showToast("Team updated!", "success");
        setTimeout(function () {
          window.location.reload();
        }, 450);
      } catch (err) {
        showToast(err.message, "error");
      }
    });
  }

  // Prompt character counter
  document.querySelectorAll(".char-counter").forEach(function (counter) {
    const targetId = counter.getAttribute("data-target");
    const maxLen = counter.getAttribute("data-max");
    const input = document.getElementById(targetId);
    if (!input) return;
    function updateCount() {
      counter.textContent = input.value.length + " / " + maxLen;
    }
    input.addEventListener("input", updateCount);
    updateCount();
  });

  // Lightbox for Round 1 reference image
  const lightboxModal = document.getElementById("lightbox-modal");
  const lightboxImg = document.getElementById("lightbox-img");
  const lightboxClose = document.getElementById("lightbox-close");
  if (lightboxModal && lightboxImg) {
    document.querySelectorAll(".js-lightbox-trigger").forEach(function (img) {
      img.addEventListener("click", function () {
        lightboxImg.src = img.getAttribute("data-full-src") || img.src;
        lightboxModal.hidden = false;
      });
    });
    if (lightboxClose) {
      lightboxClose.addEventListener("click", function () {
        lightboxModal.hidden = true;
      });
    }
    lightboxModal.addEventListener("click", function (e) {
      if (e.target === lightboxModal) {
        lightboxModal.hidden = true;
      }
    });
  }

  // Round 2 Drag-and-drop & preview
  const dropzone = document.getElementById("dropzone");
  const fileInput = document.getElementById("generated_image");
  const previewWrap = document.getElementById("image-preview-wrap");
  const dropzoneEmpty = document.getElementById("dropzone-empty");
  const previewImg = document.getElementById("image-preview");
  const fileNameSpan = document.getElementById("selected-file-name");
  const replaceBtn = document.getElementById("replace-image-btn");
  const submissionForm = document.getElementById("submission-form");

  function handleSelectedFile(file) {
    if (!file || !submissionForm) return;
    const maxMb = Number(submissionForm.getAttribute("data-max-upload-mb") || "5");
    const allowed = ["image/jpeg", "image/png", "image/webp"];
    if (!allowed.includes(file.type)) {
      showToast("Only JPG, PNG, and WebP images are allowed.", "error");
      fileInput.value = "";
      return;
    }
    if (file.size > maxMb * 1024 * 1024) {
      showToast("Image must be " + maxMb + " MB or smaller.", "error");
      fileInput.value = "";
      return;
    }

    const reader = new FileReader();
    reader.onload = function (ev) {
      previewImg.src = ev.target.result;
      fileNameSpan.textContent = file.name + " (" + (file.size / 1024).toFixed(0) + " KB)";
      previewWrap.hidden = false;
      dropzoneEmpty.hidden = true;
      dropzone.classList.add("has-preview");
    };
    reader.readAsDataURL(file);
  }

  if (dropzone && fileInput) {
    fileInput.addEventListener("change", function () {
      if (fileInput.files && fileInput.files[0]) {
        handleSelectedFile(fileInput.files[0]);
      }
    });

    dropzone.addEventListener("dragover", function (e) {
      e.preventDefault();
      dropzone.classList.add("is-dragover");
    });

    dropzone.addEventListener("dragleave", function () {
      dropzone.classList.remove("is-dragover");
    });

    dropzone.addEventListener("drop", function (e) {
      e.preventDefault();
      dropzone.classList.remove("is-dragover");
      if (fileInput.disabled) return;
      if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0]) {
        const dt = new DataTransfer();
        dt.items.add(e.dataTransfer.files[0]);
        fileInput.files = dt.files;
        handleSelectedFile(e.dataTransfer.files[0]);
      }
    });

    if (replaceBtn) {
      replaceBtn.addEventListener("click", function () {
        if (!fileInput.disabled) {
          fileInput.click();
        }
      });
    }
  }

  // Round submission (text_only, image_to_prompt, prompt_with_image)
  if (submissionForm) {
    submissionForm.addEventListener("submit", async function (e) {
      e.preventDefault();
      const submitBtn = submissionForm.querySelector("button[type='submit']");
      const originalText = submitBtn.textContent;
      submitBtn.disabled = true;
      submitBtn.textContent = "Submitting...";

      try {
        const formData = new FormData();
        formData.append("round_id", submissionForm.getAttribute("data-round-id"));
        formData.append("prompt_text", document.getElementById("prompt_text").value);

        if (fileInput && fileInput.files && fileInput.files[0]) {
          formData.append("generated_image", fileInput.files[0]);
        }

        const res = await apiFetch("/api/submissions", {
          method: "POST",
          body: formData,
        });

        const endsIso = submissionForm.getAttribute("data-ends-at");
        const endsLocal = endsIso ? new Date(endsIso).toLocaleString() : "the deadline";
        showToast("Submitted! You can edit until " + endsLocal, "success");

        if (res.submission && res.submission.generated_image_thumb_url && previewImg) {
          previewImg.src = res.submission.generated_image_thumb_url;
          const fullLink = document.getElementById("current-full-link");
          if (fullLink && res.submission.generated_image_full_url) {
            fullLink.href = res.submission.generated_image_full_url;
          }
        }
        submitBtn.textContent = originalText.includes("Image")
          ? "Update Prompt + Image"
          : "Update Prompt";
      } catch (err) {
        showToast(err.message, "error");
        submitBtn.textContent = originalText;
      } finally {
        submitBtn.disabled = false;
      }
    });
  }

  // Admin: Create Round
  const createRoundForm = document.getElementById("admin-create-round-form");
  if (createRoundForm) {
    createRoundForm.addEventListener("submit", async function (e) {
      e.preventDefault();
      try {
        const startsLocal = createRoundForm.starts_at.value;
        const endsLocal = createRoundForm.ends_at.value;
        const payload = {
          title: createRoundForm.title.value.trim(),
          description: createRoundForm.description.value.trim(),
          round_type: createRoundForm.round_type.value,
          starts_at: new Date(startsLocal).toISOString(),
          ends_at: new Date(endsLocal).toISOString(),
          max_prompt_length: Number(createRoundForm.max_prompt_length.value),
          is_active: createRoundForm.is_active.checked,
          leaderboard_enabled: createRoundForm.leaderboard_enabled.checked,
        };
        await apiFetch("/api/admin/rounds", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        showToast("Round created!", "success");
        setTimeout(function () {
          window.location.reload();
        }, 450);
      } catch (err) {
        showToast(err.message, "error");
      }
    });
  }

  // Admin: Toggle round active / reopen
  document.querySelectorAll(".js-toggle-round").forEach(function (btn) {
    btn.addEventListener("click", async function () {
      const roundId = btn.getAttribute("data-round-id");
      const nextActive = btn.getAttribute("data-next-active") === "true";
      try {
        await apiFetch("/api/admin/rounds/" + roundId, {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ is_active: nextActive }),
        });
        showToast(nextActive ? "Round reopened!" : "Round closed!", "success");
        setTimeout(function () {
          window.location.reload();
        }, 350);
      } catch (err) {
        showToast(err.message, "error");
      }
    });
  });

  // Admin: Extend deadline (+15m)
  document.querySelectorAll(".js-extend-round").forEach(function (btn) {
    btn.addEventListener("click", async function () {
      const roundId = btn.getAttribute("data-round-id");
      const currentEnd = new Date(btn.getAttribute("data-ends-at"));
      const mins = Number(btn.getAttribute("data-minutes") || "15");
      const baseMs = Math.max(currentEnd.getTime(), Date.now());
      const newEnd = new Date(baseMs + mins * 60 * 1000);
      try {
        await apiFetch("/api/admin/rounds/" + roundId, {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            ends_at: newEnd.toISOString(),
            is_active: true,
          }),
        });
        showToast("Deadline extended by " + mins + " minutes!", "success");
        setTimeout(function () {
          window.location.reload();
        }, 350);
      } catch (err) {
        showToast(err.message, "error");
      }
    });
  });

  // Admin: Delete round
  document.querySelectorAll(".js-delete-round").forEach(function (btn) {
    btn.addEventListener("click", async function () {
      const roundId = btn.getAttribute("data-round-id");
      if (!window.confirm("Delete this round and all its submissions?")) return;
      try {
        await apiFetch("/api/admin/rounds/" + roundId, { method: "DELETE" });
        showToast("Round deleted.", "success");
        setTimeout(function () {
          window.location.reload();
        }, 350);
      } catch (err) {
        showToast(err.message, "error");
      }
    });
  });

  // Admin: Upload Reference Image for image_to_prompt round
  document.querySelectorAll(".js-ref-image-form").forEach(function (form) {
    form.addEventListener("submit", async function (e) {
      e.preventDefault();
      const roundId = form.getAttribute("data-round-id");
      const input = form.querySelector("input[name='reference_image']");
      if (!input.files || !input.files[0]) {
        showToast("Select an image first.", "error");
        return;
      }
      const btn = form.querySelector("button[type='submit']");
      btn.disabled = true;
      try {
        const fd = new FormData();
        fd.append("reference_image", input.files[0]);
        await apiFetch("/api/admin/rounds/" + roundId + "/reference-image", {
          method: "POST",
          body: fd,
        });
        showToast("Reference image uploaded!", "success");
        setTimeout(function () {
          window.location.reload();
        }, 400);
      } catch (err) {
        showToast(err.message, "error");
        btn.disabled = false;
      }
    });
  });

  // Admin: Disqualify / Reinstate team
  document.querySelectorAll(".js-disqualify-btn").forEach(function (btn) {
    btn.addEventListener("click", async function () {
      const teamId = btn.getAttribute("data-team-id");
      const disqualify = btn.getAttribute("data-disqualify") === "true";
      try {
        const res = await apiFetch("/api/admin/teams/" + teamId + "/disqualify", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ is_disqualified: disqualify }),
        });
        showToast(res.message, "success");
        setTimeout(function () {
          window.location.reload();
        }, 350);
      } catch (err) {
        showToast(err.message, "error");
      }
    });
  });

  // Admin: Score submission
  document.querySelectorAll(".js-score-form").forEach(function (form) {
    form.addEventListener("submit", async function (e) {
      e.preventDefault();
      const subId = form.getAttribute("data-submission-id");
      const scoreVal = form.querySelector("input[name='score']").value;
      try {
        await apiFetch("/api/admin/submissions/" + subId + "/score", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ score: Number(scoreVal) }),
        });
        showToast("Score saved!", "success");
      } catch (err) {
        showToast(err.message, "error");
      }
    });
  });
})();
