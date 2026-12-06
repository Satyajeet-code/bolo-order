import { useCallback, useEffect, useState } from "react";

import { addNote, listNotes, type OrderNote, removeNote } from "./offlineData";

/** The order notes saved on this phone for one user: add, list, remove. Failures are shown, never swallowed. */
export function useOrderNotes(userId: string) {
  const [notes, setNotes] = useState<OrderNote[]>([]);
  const [error, setError] = useState<string | null>(null);

  const reload = useCallback(async () => {
    try {
      setNotes(await listNotes(userId));
    } catch {
      setError("Saved notes cannot be read on this phone.");
    }
  }, [userId]);

  useEffect(() => {
    void reload();
  }, [reload]);

  const add = useCallback(
    async (text: string): Promise<boolean> => {
      setError(null);
      try {
        const note = await addNote(userId, text);
        await reload();
        return note !== null;
      } catch {
        setError("This phone could not save the note. Free some space or allow site storage.");
        return false;
      }
    },
    [userId, reload],
  );

  const remove = useCallback(
    async (id: string) => {
      try {
        await removeNote(id);
        await reload();
      } catch {
        setError("The note could not be removed.");
      }
    },
    [reload],
  );

  return { notes, error, add, remove };
}
