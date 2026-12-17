import { execFile, spawn } from "node:child_process";
import { promisify } from "node:util";
import { useEffect, useState } from "react";
import { Action, ActionPanel, List, closeMainWindow, showHUD } from "@vicinae/api";

const run = promisify(execFile);
const provider = "io.github.yashwanthkamireddi.Skykeep.SearchProvider";

async function read(...args) {
  const { stdout } = await run(SKYKEEP, args, { maxBuffer: 16 << 20, timeout: 10000 });
  return JSON.parse(stdout);
}

// Search all unfinished reminders, including undated ones outside Today.
// Load each list once when the command opens. Vicinae filters locally.
async function reminders(signal) {
  const rows = [];
  for (const list of await read("--reminder-lists")) {
    if (signal.aborted) break;
    for (const item of await read("--reminders", list.id)) {
      rows.push({ ...item, listTitle: list.title });
    }
  }
  return rows;
}

// --new uses Skykeep's own quick capture. Titles never go into command
// arguments and the user can pick a list and a date before saving.
async function launch(...args) {
  const child = spawn(SKYKEEP, args, { detached: true, stdio: "ignore" });
  child.once("error", () => showHUD("Could not open Skykeep"));
  child.unref();
  await closeMainWindow();
}

async function openNote(id) {
  // The CLI searches the full text. The desktop search provider can
  // reveal a particular result even if it didn't handle that search.
  try {
    await run(BUSCTL, [
      "--user", "call", provider, "/" + provider.replaceAll(".", "/"),
      "org.gnome.Shell.SearchProvider2", "ActivateResult", "sasu", "notes/" + id, "0", "0",
    ]);
    await closeMainWindow();
  } catch {
    await showHUD("Open Skykeep and try again");
  }
}

export default function Search() {
  const [query, setQuery] = useState("");
  const [items, setItems] = useState([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    setItems([]);
    setError("");
    setLoading(false);
    if (NOTES && !query.trim()) return;
    const controller = new AbortController();
    const { signal } = controller;
    setLoading(true);
    const timer = setTimeout(async () => {
      try {
        const rows = NOTES ? await read("--search-notes", query.trim()) : await reminders(signal);
        if (!signal.aborted) setItems(rows);
      } catch (err) {
        if (!signal.aborted) setError(err.code === 2 ? "Sign in to Skykeep first" : "Could not read Skykeep");
      } finally {
        if (!signal.aborted) setLoading(false);
      }
    }, NOTES ? 220 : 0);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [query]);

  return (
    <List isLoading={loading} filtering={!NOTES}
      onSearchTextChange={NOTES ? setQuery : undefined}
      searchBarPlaceholder={NOTES ? "Search Apple Notes" : "Search reminders and lists"}>
      {error && <List.Item title={error} actions={
        <ActionPanel><Action title="Open Skykeep" onAction={() => launch()} /></ActionPanel>
      } />}
      {items.map((item) => (
        <List.Item key={item.id} id={item.id} title={item.title || "Untitled"}
          subtitle={NOTES ? undefined : item.listTitle}
          keywords={NOTES ? undefined : [item.listTitle, item.notes || ""]}
          icon={NOTES ? "Notes.png" : "Reminders.png"}
          actions={<ActionPanel>
            {NOTES
              ? <Action title="Open Note" onAction={() => openNote(item.id)} />
              : <Action title="Open Reminder" onAction={() => launch("--reminder", item.id)} />}
            {!NOTES && <Action title="New Reminder" onAction={() => launch("--new", "reminder")} />}
          </ActionPanel>}
        />
      ))}
      {!NOTES && <List.Item title="New Apple Reminder" icon="Reminders.png" actions={
        <ActionPanel><Action title="New Reminder" onAction={() => launch("--new", "reminder")} /></ActionPanel>
      } />}
      <List.EmptyView title={NOTES && !query.trim() ? "Type words from a note" : "No matches"} />
    </List>
  );
}
