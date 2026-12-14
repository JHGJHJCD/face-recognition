// מעבר אוטומטי על כל המסע של "אלבום לכל ילד" — כלי בדיקה (נבנה 14/12/2026).
//
// איך משתמשים:
//   1. תיקיית הדגמה:   set SORTER_KEEP=<נתיב>  ואז  python tests\test_sorter.py   (משאיר שם תיקייה עם 2 אנשים, סרטון, כפולות ומטושטשת)
//   2. הפעלה:          python sorter_main.py --dev --source <נתיב>                (פורט 8765, אסימון dev)
//   3. לפתוח בדפדפן    http://127.0.0.1:8765/dev/   ולהריץ את הקובץ הזה בקונסולה, ואז:   await sorterWalk(["מוישי", "שרי"])
//
// מחזיר שורת סיכום לכל שלב. שמות לפי סדר הקבוצות; שם ריק = "בלי אלבום". קבוצות מעבר לרשימה מדולגות.
// שים לב: סורק ומעתיק באמת (נוצרת תיקיית "<מקור> - מסודר"), ושומר את השמות ב-data/sorter_people.npz — למחוק אחרי בדיקה.
// מלכודת: לא לפתוח את הדף בשני חלונות ולטעון מחדש אחד מהם באמצע עבודה — טעינה מחדש מאפסת את המצב לכולם.
async function sorterWalk(kidNames = ["מוישי", "שרי"], scanTimeoutSec = 180) {
  const w = ms => new Promise(r => setTimeout(r, ms));
  const g = id => document.getElementById(id);
  const ok = el => [...el.querySelectorAll("img")].filter(x => x.naturalWidth > 0).length;
  const log = [];
  for (let k = 0; k < 40 && g("go1").disabled; k++) await w(300);
  if (g("go1").disabled) return "שלב 1: אין תיקייה או שאין בה תמונות — " + g("lead1").innerText;
  log.push("1: " + g("lead1").innerText);
  g("go1").click();
  await w(1500);
  for (let k = 0; k < scanTimeoutSec * 2 && g("go2").disabled && step === 2 && !g("go2").hidden; k++) await w(500);
  log.push(`2: ${g("scanTitle").textContent} | ${g("scanStats").textContent} | תמונות בטבעת: ${ok(g("ring"))}`);
  if (g("go2").disabled || g("go2").hidden) return log.join("\n") + "\nנעצר: הסריקה לא הסתיימה או שלא נמצאו קבוצות. stage=" + S.stage + " err=" + S.error;
  g("go2").click();
  await w(700);
  for (let k = 0; step === 3 && k < 40; k++) {
    const name = kidNames[i] || "";
    log.push(`3.${i + 1}: ${g("whoLead").textContent} | מניפה: ${ok(g("fanIn"))} | ← "${name}"`);
    if (name) { g("whoName").value = name; g("whoSave").click(); } else g("whoSkip").click();
    await w(1300);
  }
  for (let k = 0; step === 4 && k < 20; k++) { log.push("4: " + g("mergeTitle").textContent + " ← לא"); g("mergeNo").click(); await w(400); }
  await w(900);
  log.push(`5: ${g("sumBody").innerText.replace(/\s+/g, " ")} | ${g("spaceBox").innerText}`);
  if (step !== 5 || g("go5").disabled) return log.join("\n") + "\nנעצר לפני ההעתקה. " + g("err5").textContent;
  g("go5").click();
  await w(1000);
  for (let k = 0; k < 240 && g("openDir").hidden; k++) await w(500);
  await w(1500);
  const r = S.result;
  log.push(`6: ${g("doneTitle").textContent} | ${g("doneLead").textContent} | אלבומים: ${g("finalBooks").children.length} | שגיאות: ${r ? r.errors.length : "?"} | ${r ? r.root : ""}`);
  return log.join("\n");
}
