/** Tracks background work independently of HTTP connections during shutdown. */
export class Shutdown {
  private controller = new AbortController();
  private active = new Set<Promise<void>>();

  public get stopping(): boolean {
    return this.signal.aborted;
  }

  public set stopping(stopping: boolean) {
    if (stopping) {
      this.stop();
    } else if (this.stopping) {
      this.controller = new AbortController();
    }
  }

  public get signal(): AbortSignal {
    return this.controller.signal;
  }

  public async run(work: () => Promise<void>): Promise<void> {
    if (this.stopping) return;
    // Register before invoking work, including work that starts nested jobs.
    const pending = Promise.resolve().then(work);
    this.active.add(pending);
    try {
      await pending;
    } finally {
      this.active.delete(pending);
    }
  }

  public stop(): void {
    this.controller.abort();
  }

  public async drain(): Promise<void> {
    while (this.active.size) {
      await Promise.allSettled([...this.active]);
    }
  }
}

export default new Shutdown();
