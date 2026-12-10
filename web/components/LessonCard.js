"use client";

import { useEffect, useState } from "react";
import { Markdown } from "./ui/Markdown";

const LESSON_KEY = "wb_lesson";
const OPEN_KEY = "wb_lesson_open";

// 右侧可折叠的"本课提示卡"。内容来自 web/content/lessons/NN.md；记住上次看的是哪课、开着还是收着。
export default function LessonCard({ lessons }) {
  const [open, setOpen] = useState(false);
  const [lesson, setLesson] = useState(lessons[0]?.lesson || "");
  const [card, setCard] = useState(null);
  const [error, setError] = useState("");

  useEffect(() => {
    const stored = window.localStorage.getItem(LESSON_KEY);
    if (lessons.some(item => item.lesson === stored)) setLesson(stored);
    setOpen(window.localStorage.getItem(OPEN_KEY) === "1");
  }, [lessons]);

  useEffect(() => {
    if (!open || !lesson) return undefined;
    let cancelled = false;
    setError("");
    fetch(`/lesson-cards/${lesson}`).then(async response => {
      const body = await response.json();
      if (cancelled) return;
      if (response.ok) setCard(body);
      else { setCard(null); setError(body.detail || "提示卡读不出来"); }
    }).catch(() => { if (!cancelled) setError("提示卡读不出来"); });
    return () => { cancelled = true; };
  }, [open, lesson]);

  function toggle() {
    window.localStorage.setItem(OPEN_KEY, open ? "0" : "1");
    setOpen(!open);
  }

  function choose(next) {
    window.localStorage.setItem(LESSON_KEY, next);
    setLesson(next);
  }

  if (lessons.length === 0) return null;
  if (!open) return <aside className="lesson-card closed"><button type="button" onClick={toggle} aria-expanded="false">本课提示卡</button></aside>;
  return <aside className="lesson-card" aria-label="本课提示卡">
    <div className="lesson-head">
      <strong>本课提示卡</strong>
      <button type="button" className="button small ghost" onClick={toggle} aria-expanded="true">收起</button>
    </div>
    <label className="lesson-pick">第几课 <select value={lesson} onChange={event => choose(event.target.value)}>
      {lessons.map(item => <option key={item.lesson} value={item.lesson}>{item.title}</option>)}</select></label>
    {error ? <div className="error-note" role="alert">{error}</div>
      : card?.lesson === lesson ? <Markdown source={card.source} />
      : <div className="loading"><span className="spinner" aria-hidden="true" />加载中…</div>}
  </aside>;
}
