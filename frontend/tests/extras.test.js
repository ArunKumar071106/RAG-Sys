import { afterEach, describe, expect, it, vi } from "vitest";
import { answerResult, flush, jsonResponse, loadPage, noAnswerResult } from "./load.js";

const $ = (selector) => document.querySelector(selector);
const $$ = (selector) => [...document.querySelectorAll(selector)];
const field = () => $("#chat-message");

function ask(text) {
  field().value = text;
  field().dispatchEvent(new Event("input", { bubbles: true }));
  field().dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true }));
}

afterEach(() => {
  window.localStorage.clear();
  delete window.SpeechRecognition;
  delete window.webkitSpeechRecognition;
});

describe("feedback on answers", () => {
  it("sends thumbs up, and thumbs down with what was wrong", async () => {
    const fetchMock = vi.fn((url) => Promise.resolve(jsonResponse(String(url).includes("/api/feedback") ? { ok: true } : answerResult)));
    loadPage(fetchMock);
    ask("How do I get admission?");
    await flush();
    await flush();
    const feedbackCalls = () =>
      fetchMock.mock.calls.filter(([url]) => String(url).includes("/api/feedback")).map(([, init]) => JSON.parse(init.body));

    $('button[aria-label="No, not helpful"]').click();
    const comment = $(".feedback input");
    comment.value = "No fee amount";
    $(".feedback form").dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    expect(feedbackCalls()).toEqual([
      { question: "How do I get admission?", answer: answerResult.answer, rating: "down", comment: "No fee amount" },
    ]);
    expect($(".feedback").textContent).toContain("Thank you");

    ask("Second question");
    await flush();
    await flush();
    $$('button[aria-label="Yes, helpful"]').pop().click();
    expect(feedbackCalls().pop()).toMatchObject({ question: "Second question", rating: "up" });
  });
});

describe("talking to a person", () => {
  it("offers call and email under an answer, and the full contact card when the website has no answer", async () => {
    let reply = answerResult;
    loadPage(() => Promise.resolve(jsonResponse(reply)));
    ask("What are the hostel facilities?");
    await flush();
    await flush();
    const links = $$(".talk a").map((a) => a.getAttribute("href"));
    expect(links).toEqual(["tel:04562251111", "mailto:admissions@aaacet.ac.in"]); // no WhatsApp until a number is set
    reply = noAnswerResult;
    ask("zzqx");
    await flush();
    await flush();
    const last = $$(".message--assistant").pop();
    expect(last.querySelector(".contact-card")).not.toBeNull();
    expect(last.querySelector(".talk")).toBeNull(); // not twice
  });
});

describe("asking by voice", () => {
  it("is hidden where the browser cannot listen", () => {
    loadPage();
    expect($(".chat-input__mic").hidden).toBe(true);
  });

  it("puts the spoken words in the question box, in the chat's language", () => {
    const made = [];
    window.SpeechRecognition = class {
      constructor() {
        made.push(this);
      }
      start() {}
      stop() {
        this.onend();
      }
    };
    loadPage();
    const mic = $(".chat-input__mic");
    expect(mic.hidden).toBe(false);
    mic.click();
    expect(made[0].lang).toBe("en-IN");
    expect(mic.getAttribute("aria-pressed")).toBe("true");
    expect($(".chat-input__status").textContent).toContain("Listening");
    made[0].onresult({ results: [[{ transcript: "hostel fees" }]] });
    expect(field().value).toBe("hostel fees");
    expect($(".chat-input__send").disabled).toBe(false);
    made[0].onend();
    expect(mic.getAttribute("aria-pressed")).toBe("false");
    made.length = 0;
    $(".chat__lang").click(); // Tamil
    mic.click();
    expect(made[0].lang).toBe("ta-IN");
  });

  it("the first time says that it understands English and Tamil, and listens in the language picked there", async () => {
    const made = [];
    window.SpeechRecognition = class {
      constructor() {
        made.push(this);
      }
      start() {}
      stop() {
        this.onend();
      }
    };
    const fetchMock = vi.fn(() => Promise.resolve(jsonResponse({ ...answerResult, language: "tamil", language_requested: false })));
    window.localStorage.removeItem("arivazhai-voice-guide");
    loadPage(fetchMock);
    const asked = () => fetchMock.mock.calls.filter(([url]) => String(url).includes("/api/chat")).map(([, init]) => JSON.parse(init.body));
    const guide = $(".voice-guide");
    guide.showModal = () => guide.setAttribute("open", ""); // jsdom has no <dialog>
    guide.close = () => guide.removeAttribute("open");
    $(".chat-input__mic").click();
    expect(guide.hasAttribute("open")).toBe(true);
    expect(made).toHaveLength(0); // not listening yet
    expect(guide.textContent).toContain("I understand English. Change to Tamil if you prefer to speak in Tamil.");
    expect(guide.textContent).toContain("எனக்கு தமிழ் புரியும். தமிழில் பேச விரும்பினால் தமிழுக்கு மாற்றிக்கொள்ளலாம்.");
    expect(document.activeElement.textContent).toBe("Speak in English"); // the chat's language
    guide.querySelector('[data-speak="ta"]').click();
    expect(guide.hasAttribute("open")).toBe(false);
    expect(made[0].lang).toBe("ta-IN");
    expect($(".chat__lang").getAttribute("aria-label")).toBe("Show the chat in English"); // the chat is in Tamil too
    made[0].onend();
    $(".chat-input__mic").click(); // from now on it listens at once
    expect(guide.hasAttribute("open")).toBe(false);
    expect(made[1].lang).toBe("ta-IN");
    made[1].onresult({ results: [[{ transcript: "hostel fees" }]] });
    made[1].onend();
    $(".chat-input__send").click();
    await flush();
    await flush();
    expect(asked()[0].language).toEqual({ setting: "ta", via: "voice", earlier: "", requested: false });

    // a suggestion that was only picked keeps the conversation's language; one that was changed is the visitor's own
    $(".message--assistant > .suggestions .chip").click();
    $(".chat-input__send").click();
    await flush();
    await flush();
    expect(asked()[1].language).toEqual({ setting: "ta", via: "picked", earlier: "tamil", requested: false });
    $$(".message--assistant > .suggestions .chip").pop().click();
    field().value += " please";
    field().dispatchEvent(new Event("input", { bubbles: true }));
    $(".chat__lang").click(); // English: the last answer's language no longer counts
    $(".chat-input__send").click();
    await flush();
    await flush();
    expect(asked()[2].language).toEqual({ setting: "en", via: "typed", earlier: "", requested: false });
  });

  it("says when the microphone is blocked", () => {
    window.webkitSpeechRecognition = class {
      start() {
        this.onerror({ error: "not-allowed" });
      }
    };
    loadPage();
    $(".chat-input__mic").click();
    expect($(".chat-input__status").textContent).toContain("Microphone access was blocked");
  });
});

describe("Tamil", () => {
  it("switches the chat's words and questions to Tamil and remembers it", async () => {
    const fetchMock = vi.fn(() => Promise.resolve(jsonResponse(answerResult)));
    loadPage(fetchMock);
    const lang = $(".chat__lang");
    expect(lang.getAttribute("aria-label")).toBe("Show the chat in Tamil");
    lang.click();
    expect(lang.getAttribute("aria-label")).toBe("Show the chat in English");
    expect($$("#welcome-suggestions .chip")[3].textContent).toBe("ஆன்லைனில் சேர்க்கைக்கு எப்படி விண்ணப்பிப்பது?");
    expect(field().getAttribute("placeholder")).toContain("கேளுங்கள்");
    expect($(".chat__new").textContent).toBe("புதிய உரையாடல்");
    expect(window.localStorage.getItem("arivazhai-lang")).toBe("ta");

    $$("#welcome-suggestions .chip")[3].click();
    $(".chat-input__send").click(); // asked in Tamil: the AI model answers in Tamil
    await flush();
    await flush();
    const asked = JSON.parse(fetchMock.mock.calls.find(([url]) => String(url).includes("/api/chat"))[1].body);
    expect(asked.message).toBe("ஆன்லைனில் சேர்க்கைக்கு எப்படி விண்ணப்பிப்பது?");
    expect($(".feedback").textContent).toContain("உதவியாக");

    loadPage(); // the next visit opens in Tamil
    expect($(".chat__lang").getAttribute("aria-label")).toBe("Show the chat in English");
  });
});
