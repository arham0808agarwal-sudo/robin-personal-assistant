const conversation = document.querySelector("#conversation");
const form = document.querySelector("#chatForm");
const input = document.querySelector("#messageInput");
const micButton = document.querySelector("#micButton");
const sendButton = document.querySelector(".send");
const status = document.querySelector("#status");
const statusText = document.querySelector("#statusText");

let history = [];
let listening = false;
let voiceEnabled = true;

function setStatus(text, state = "") {
  statusText.textContent = text;
  status.className = `status ${state}`.trim();
}

async function checkHealth() {
  try {
    const response = await fetch("/api/health", { cache: "no-store" });
    const data = await response.json();
    setStatus(response.ok ? "Ollama ready" : "Ollama unavailable", response.ok ? "ready" : "error");
  } catch {
    setStatus("Assistant unavailable", "error");
  }
}

function addMessage(role, text) {
  const article = document.createElement("article");
  article.className = `message ${role}`;
  const avatar = document.createElement("div");
  avatar.className = "avatar";
  avatar.textContent = role === "assistant" ? "R" : "Y";
  const bubble = document.createElement("div");
  bubble.className = "bubble";
  const paragraph = document.createElement("p");
  paragraph.textContent = text;
  bubble.appendChild(paragraph);
  article.appendChild(avatar);
  article.appendChild(bubble);
  conversation.appendChild(article);
  conversation.scrollTop = conversation.scrollHeight;
  history.push({ role, content: text });
  history = history.slice(-24);
}

function speak(text) {
  if (!voiceEnabled || !("speechSynthesis" in window)) return;
  window.speechSynthesis.cancel();
  const utterance = new SpeechSynthesisUtterance(text);
  utterance.rate = 1;
  utterance.pitch = 1;
  window.speechSynthesis.speak(utterance);
}

async function sendMessage(text) {
  const message = text.trim();
  if (!message) return;
  addMessage("user", message);
  input.value = "";
  input.disabled = true;
  sendButton.disabled = true;

  try {
    const response = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message, history: history.slice(0, -1) })
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "The assistant could not respond.");
    if (data.action) {
      if (!window.confirm(data.reply)) {
        addMessage("assistant", "Okay, I won't open it.");
        return;
      }
      const actionResponse = await fetch("/api/action", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action: data.action, confirmed: true })
      });
      const actionResult = await actionResponse.json();
      if (!actionResponse.ok) throw new Error(actionResult.error || "That task could not be completed.");
      addMessage("assistant", actionResult.reply);
      speak(actionResult.reply);
      return;
    }
    addMessage("assistant", data.reply);
    speak(data.reply);
  } catch (error) {
    const message = error.message || "Could not reach the assistant.";
    addMessage("assistant", message);
    speak(message);
  } finally {
    input.disabled = false;
    sendButton.disabled = false;
    input.focus();
  }
}

form.addEventListener("submit", event => {
  event.preventDefault();
  sendMessage(input.value);
});

const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;

if (SpeechRecognition) {
  const recognition = new SpeechRecognition();
  recognition.continuous = true;
  recognition.interimResults = true;
  recognition.lang = "en-US";

  recognition.onstart = () => {
    listening = true;
    micButton.classList.add("listening");
    micButton.setAttribute("aria-label", "Stop voice input");
  };

  recognition.onend = () => {
    listening = false;
    micButton.classList.remove("listening");
    micButton.setAttribute("aria-label", "Start voice input");
  };

  recognition.onresult = event => {
    let finalText = "";
    for (let i = event.resultIndex; i < event.results.length; i++) {
      if (event.results[i].isFinal) finalText += event.results[i][0].transcript;
    }
    finalText = finalText.trim();
    if (!finalText) return;

    const command = finalText.toLowerCase();
    if (command.includes("stop listening")) {
      recognition.stop();
      window.speechSynthesis?.cancel();
      return;
    }
    if (command.includes("mute voice") || command.includes("silence voice")) {
      voiceEnabled = false;
      window.speechSynthesis?.cancel();
      addMessage("assistant", "Voice responses muted.");
      return;
    }
    if (command.includes("voice on") || command.includes("unmute voice")) {
      voiceEnabled = true;
      speak("Voice responses enabled.");
      return;
    }
    if (command.includes("clear conversation")) {
      history = [];
      conversation.replaceChildren();
      addMessage("assistant", "Conversation cleared.");
      return;
    }

    const wakeIndex = command.indexOf("hey robin");
    if (wakeIndex >= 0) {
      sendMessage(finalText.slice(wakeIndex + "hey robin".length).trim());
    } else if (listening) {
      sendMessage(finalText);
    }
  };

  micButton.addEventListener("click", () => {
    if (listening) recognition.stop();
    else recognition.start();
  });
} else {
  micButton.disabled = true;
  micButton.title = "Voice recognition is not supported in this browser";
}

checkHealth();
setInterval(checkHealth, 15000);
