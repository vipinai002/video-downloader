import { safeFolder } from "./hls.js";
import { getFolder, getSettings, setFolder, setSettings } from "./settings.js";

const $ = (id) => document.getElementById(id);
const radios = (name) => [...document.querySelectorAll(`input[name=${name}]`)];
let timer;

async function save(patch) {
  await setSettings(patch);
  $("saved").textContent = "Saved ✓";
  clearTimeout(timer);
  timer = setTimeout(() => { $("saved").textContent = ""; }, 1500);
}
const choose = (name, value) => radios(name).forEach((r) => { r.checked = r.value === value; });

async function showFolder() {
  const dir = await getFolder().catch(() => null);
  $("folderName").textContent = dir ? dir.name : "No folder chosen yet";
  $("pick").textContent = dir ? "Change folder…" : "Choose folder…";
  return dir;
}

async function pick() {
  try {
    const dir = await window.showDirectoryPicker({ id: "videos", mode: "readwrite", startIn: "videos" });
    if ((await dir.requestPermission({ mode: "readwrite" })) !== "granted") return false;
    await setFolder(dir);
    await showFolder();
    choose("saveMode", "folder");
    await save({ saveMode: "folder" });
    return true;
  } catch (e) {
    if (e.name !== "AbortError") $("folderHint").textContent = "The browser wouldn't allow that folder. Try another one.";
    return false;
  }
}

const s = await getSettings();
choose("saveMode", s.saveMode);
choose("engine", s.engine);
$("subfolder").value = s.subfolder;
$("quality").value = String(s.quality);
await showFolder();
if (!window.showDirectoryPicker) {      // Brave turns this off unless the user enables it
  $("pick").disabled = true;
  radios("saveMode").find((r) => r.value === "folder").disabled = true;
  $("folderHint").textContent = navigator.brave
    ? "Brave has this switched off. To use it, open brave://flags/#file-system-access-api, choose Enabled and restart Brave."
    : "This browser doesn't support it.";
}

$("pick").addEventListener("click", pick);
$("subfolder").addEventListener("change", (e) => {
  e.target.value = safeFolder(e.target.value).replaceAll("/", "\\");
  save({ subfolder: e.target.value });
});
$("quality").addEventListener("change", (e) => save({ quality: Number(e.target.value) }));
radios("engine").forEach((r) => r.addEventListener("change", () => save({ engine: r.value })));
radios("saveMode").forEach((r) => r.addEventListener("change", async () => {
  if (r.value !== "folder" || (await getFolder().catch(() => null))) return save({ saveMode: r.value });
  if (!(await pick())) choose("saveMode", (await getSettings()).saveMode);   // cancelled: keep the old choice
}));
