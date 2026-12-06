// What this phone keeps for itself, in IndexedDB, so a lost connection, a refresh or a crash does not lose work:
//   notes    order notes typed while offline, waiting to be handed to the agent (per user, until sent or deleted)
//   journal  the last call's conversation (per user, cleared at log out)
//   profile  the last logged-in salesman, so the app opens without a network (cleared at log out)
// Nothing here is a secret: no password, no token (the login cookie is HttpOnly and is not readable from the page).

const DATABASE_NAME = "bolo-order";
const DATABASE_VERSION = 1;

export type StoreName = "notes" | "journal" | "profile";

const KEY_PATHS: Record<StoreName, string> = { notes: "id", journal: "userId", profile: "key" };

/** A thin promise layer over IndexedDB. A factory is passed in so a test can use a fake one. */
export class LocalStore {
  private opened: Promise<IDBDatabase> | null = null;

  constructor(private readonly factory: IDBFactory | undefined = globalThis.indexedDB) {}

  /** False where IndexedDB does not exist (some private-browsing modes): callers say so instead of failing quietly. */
  get available(): boolean {
    return this.factory !== undefined;
  }

  private open(): Promise<IDBDatabase> {
    if (!this.factory) {
      return Promise.reject(new Error("IndexedDB is not available in this browser."));
    }
    if (!this.opened) {
      const factory = this.factory;
      this.opened = new Promise((resolve, reject) => {
        const request = factory.open(DATABASE_NAME, DATABASE_VERSION);
        request.onupgradeneeded = () => {
          for (const [name, keyPath] of Object.entries(KEY_PATHS)) {
            if (!request.result.objectStoreNames.contains(name)) {
              request.result.createObjectStore(name, { keyPath });
            }
          }
        };
        request.onsuccess = () => resolve(request.result);
        request.onerror = () => reject(request.error ?? new Error("Could not open the local database."));
      });
      this.opened.catch(() => {
        this.opened = null; // a failed open is tried again next time
      });
    }
    return this.opened;
  }

  private async run<T>(store: StoreName, mode: IDBTransactionMode, action: (objects: IDBObjectStore) => IDBRequest<T>) {
    const database = await this.open();
    return new Promise<T>((resolve, reject) => {
      const transaction = database.transaction(store, mode);
      const request = action(transaction.objectStore(store));
      // A write is done when its transaction completes (the data is stored), not when the request answers.
      transaction.oncomplete = () => resolve(request.result);
      transaction.onerror = () => reject(transaction.error ?? new Error("The local database failed."));
      transaction.onabort = () => reject(transaction.error ?? new Error("The local database stopped."));
    });
  }

  put<T>(store: StoreName, value: T): Promise<unknown> {
    return this.run(store, "readwrite", (objects) => objects.put(value));
  }

  get<T>(store: StoreName, key: string): Promise<T | undefined> {
    return this.run<T | undefined>(store, "readonly", (objects) => objects.get(key));
  }

  getAll<T>(store: StoreName): Promise<T[]> {
    return this.run<T[]>(store, "readonly", (objects) => objects.getAll());
  }

  remove(store: StoreName, key: string): Promise<unknown> {
    return this.run(store, "readwrite", (objects) => objects.delete(key));
  }
}

/** The store of the page. */
export const localStore = new LocalStore();
