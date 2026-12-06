import { IDBFactory } from "fake-indexeddb";
import { describe, expect, it } from "vitest";

import type { User } from "../api/ApiClient";
import { LocalStore } from "./LocalStore";
import {
  addNote,
  cleanNote,
  forgetUser,
  listNotes,
  loadJournal,
  MAX_NOTE_CHARS,
  rememberedUser,
  rememberUser,
  removeNote,
  saveJournal,
} from "./offlineData";

function freshStore(): LocalStore {
  return new LocalStore(new IDBFactory());
}

const salesman: User = {
  id: "u-1",
  email: "ravi@example.com",
  role: "salesman",
  distributor_id: "d-1",
  distributor_name: "Sharma Distributors",
};

describe("order notes", () => {
  it("cleans a note: one line, no padding, a limit the server accepts, nothing for an empty one", () => {
    expect(cleanNote("  sharma  store \n 2 carton parle ")).toBe("sharma store 2 carton parle");
    expect(cleanNote("x".repeat(MAX_NOTE_CHARS + 50))).toHaveLength(MAX_NOTE_CHARS);
    expect(cleanNote("   \n ")).toBeNull();
  });

  it("keeps a note on the phone until it is removed", async () => {
    const store = freshStore();

    const note = await addNote("u-1", "sharma store 2 carton parle", store);
    expect(await listNotes("u-1", store)).toEqual([note]);

    await removeNote(note!.id, store);
    expect(await listNotes("u-1", store)).toEqual([]);
  });

  it("saves nothing for an empty note", async () => {
    const store = freshStore();

    expect(await addNote("u-1", "   ", store)).toBeNull();
    expect(await listNotes("u-1", store)).toEqual([]);
  });

  it("survives the page being closed: a new store on the same database still finds the note", async () => {
    const factory = new IDBFactory();
    await addNote("u-1", "verma traders 5 surf excel", new LocalStore(factory));

    const reopened = await listNotes("u-1", new LocalStore(factory));

    expect(reopened.map((note) => note.text)).toEqual(["verma traders 5 surf excel"]);
  });

  it("lists the oldest first, and only the notes of that user", async () => {
    const store = freshStore();
    const first = await addNote("u-1", "first", store);
    await new Promise((resolve) => setTimeout(resolve, 5));
    const second = await addNote("u-1", "second", store);
    await addNote("u-2", "someone else's", store);

    expect((await listNotes("u-1", store)).map((note) => note.id)).toEqual([first!.id, second!.id]);
  });
});

describe("the saved conversation", () => {
  it("saves the newest copy of the conversation and reads it back", async () => {
    const store = freshStore();
    await saveJournal("u-1", [{ id: 1, salesman: "sharma store", agent: "" }], store);
    await saveJournal(
      "u-1",
      [
        { id: 1, salesman: "sharma store", agent: "Sharma General Store, sahi?" },
        { id: 2, salesman: "haan", agent: "" },
      ],
      store,
    );

    const saved = await loadJournal("u-1", store);

    expect(saved?.turns).toHaveLength(2);
    expect(saved?.turns[0].agent).toBe("Sharma General Store, sahi?");
  });

  it("is kept for each user separately and is null before the first call", async () => {
    const store = freshStore();
    await saveJournal("u-1", [{ id: 1, salesman: "hello", agent: "" }], store);

    expect(await loadJournal("u-2", store)).toBeNull();
  });
});

describe("the remembered salesman", () => {
  it("remembers a salesman, so the app can open without a network", async () => {
    const store = freshStore();

    await rememberUser(salesman, store);

    expect(await rememberedUser(store)).toEqual(salesman);
  });

  it("does not remember an admin", async () => {
    const store = freshStore();

    await rememberUser({ ...salesman, role: "admin" }, store);

    expect(await rememberedUser(store)).toBeNull();
  });

  it("forgets the user and the conversation at log out, but keeps the unsent notes", async () => {
    const store = freshStore();
    await rememberUser(salesman, store);
    await saveJournal("u-1", [{ id: 1, salesman: "hello", agent: "" }], store);
    await addNote("u-1", "unsent order", store);

    await forgetUser("u-1", store);

    expect(await rememberedUser(store)).toBeNull();
    expect(await loadJournal("u-1", store)).toBeNull();
    expect(await listNotes("u-1", store)).toHaveLength(1);
  });
});

describe("a browser without IndexedDB", () => {
  it("says so instead of failing quietly", async () => {
    const store = new LocalStore(undefined);

    expect(store.available).toBe(false);
    await expect(addNote("u-1", "a note", store)).rejects.toThrow("not available");
  });
});
