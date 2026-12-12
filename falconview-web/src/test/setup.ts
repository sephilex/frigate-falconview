/**
 * Vitest setup. Node 25+ ships an experimental global localStorage that is
 * undefined without --localstorage-file and shadows the jsdom one, so an
 * in-memory Storage is installed when the environment has none.
 */

class MemoryStorage implements Storage {
  private data = new Map<string, string>();

  get length(): number {
    return this.data.size;
  }

  clear(): void {
    this.data.clear();
  }

  getItem(key: string): string | null {
    return this.data.has(key) ? (this.data.get(key) as string) : null;
  }

  key(index: number): string | null {
    return Array.from(this.data.keys())[index] ?? null;
  }

  removeItem(key: string): void {
    this.data.delete(key);
  }

  setItem(key: string, value: string): void {
    this.data.set(key, String(value));
  }
}

if (typeof window !== "undefined" && !window.localStorage) {
  const storage = new MemoryStorage();
  Object.defineProperty(globalThis, "localStorage", {
    configurable: true,
    get: () => storage,
  });
  Object.defineProperty(window, "localStorage", {
    configurable: true,
    get: () => storage,
  });
}
