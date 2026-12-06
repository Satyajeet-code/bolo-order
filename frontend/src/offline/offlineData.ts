import type { User } from "../api/ApiClient";
import type { Turn } from "../voice/transcript";
import { LocalStore, localStore } from "./LocalStore";

// The three things kept on the phone (see LocalStore.ts). Every function takes the store so a test can pass its own.

/** An order note typed while offline (or any time), waiting to be handed to the agent. */
export interface OrderNote {
  id: string;
  userId: string;
  text: string;
  savedAt: string;
}

export const MAX_NOTE_CHARS = 500; // the server accepts typed lines up to this length (schemas/voice.py)

/** The note text to save, or null when there is nothing to save. */
export function cleanNote(text: string): string | null {
  const clean = text.replace(/\s+/g, " ").trim().slice(0, MAX_NOTE_CHARS);
  return clean === "" ? null : clean;
}

/** Saves a note on this phone. Rejects when the phone cannot store it (the caller tells the person). */
export async function addNote(userId: string, text: string, store: LocalStore = localStore): Promise<OrderNote | null> {
  const clean = cleanNote(text);
  if (clean === null) {
    return null;
  }
  const note: OrderNote = { id: crypto.randomUUID(), userId, text: clean, savedAt: new Date().toISOString() };
  await store.put("notes", note);
  return note;
}

/** The notes of one user, oldest first. */
export async function listNotes(userId: string, store: LocalStore = localStore): Promise<OrderNote[]> {
  const notes = await store.getAll<OrderNote>("notes");
  return notes.filter((note) => note.userId === userId).sort((a, b) => a.savedAt.localeCompare(b.savedAt));
}

export function removeNote(id: string, store: LocalStore = localStore): Promise<unknown> {
  return store.remove("notes", id);
}

interface JournalRecord {
  userId: string;
  turns: Turn[];
  savedAt: string;
}

/** Keeps the conversation of the call on this phone (the newest copy replaces the older one). */
export async function saveJournal(userId: string, turns: Turn[], store: LocalStore = localStore): Promise<void> {
  const record: JournalRecord = { userId, turns, savedAt: new Date().toISOString() };
  await store.put("journal", record);
}

/** The last conversation saved for this user, or null. */
export async function loadJournal(userId: string, store: LocalStore = localStore): Promise<JournalRecord | null> {
  return (await store.get<JournalRecord>("journal", userId)) ?? null;
}

interface ProfileRecord {
  key: "last-user";
  user: User;
}

/** Remembers the logged-in salesman so the app can open without a network. Admins are not remembered: their screen is live data. */
export async function rememberUser(user: User, store: LocalStore = localStore): Promise<void> {
  if (user.role === "salesman") {
    await store.put<ProfileRecord>("profile", { key: "last-user", user });
  }
}

export async function rememberedUser(store: LocalStore = localStore): Promise<User | null> {
  return (await store.get<ProfileRecord>("profile", "last-user"))?.user ?? null;
}

/** At log out: the remembered user and the saved conversation go. Unsent notes stay: they are the person's own work. */
export async function forgetUser(userId: string | null, store: LocalStore = localStore): Promise<void> {
  await store.remove("profile", "last-user");
  if (userId) {
    await store.remove("journal", userId);
  }
}
