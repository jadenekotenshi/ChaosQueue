// Settings page. Talks only to the plugin (never to the server directly) and never receives the saved token back.
let socket = null;
let contextId = "";
let actionId = "";

const $ = (id) => document.getElementById(id);

function say(text, kind) {
  const el = $("msg");
  el.textContent = text;
  el.className = kind || "";
}

function send(payload) {
  if (socket && socket.readyState === WebSocket.OPEN) {
    socket.send(JSON.stringify({ event: "sendToPlugin", action: actionId, context: contextId, payload }));
  }
}

function form(event) {
  return { event, baseUrl: $("base").value, token: $("token").value };
}

window.connectElgatoStreamDeckSocket = function (port, uuid, registerEvent, _info, actionInfo) {
  contextId = uuid;
  try {
    actionId = JSON.parse(actionInfo).action || "";
  } catch (e) {
    actionId = "";
  }
  socket = new WebSocket("ws://127.0.0.1:" + port);
  socket.onopen = function () {
    socket.send(JSON.stringify({ event: registerEvent, uuid: uuid }));
    send({ event: "load" });
  };
  socket.onmessage = function (e) {
    let m;
    try {
      m = JSON.parse(e.data);
    } catch (err) {
      return;
    }
    if (m.event !== "sendToPropertyInspector" || !m.payload) return;
    const p = m.payload;
    if (p.event === "settings") {
      $("base").value = p.baseUrl || "";
      $("token").value = "";
      $("token").placeholder = p.tokenSet ? "Saved. Leave blank to keep it." : "Paste the token here";
    } else if (p.event === "saved" || p.event === "tested") {
      say(p.message || "", p.ok ? "ok" : "bad");
      if (p.event === "saved" && p.ok) {
        $("token").value = "";
        $("token").placeholder = "Saved. Leave blank to keep it.";
      }
    }
  };
};

$("save").addEventListener("click", function () {
  say("Saving...", "");
  send(form("save"));
});
$("test").addEventListener("click", function () {
  say("Testing...", "");
  send(form("test"));
});
