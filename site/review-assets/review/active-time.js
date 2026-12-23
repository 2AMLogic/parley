// Active time is the time between a reviewer's actions. A gap longer than the idle limit adds nothing.
export const idleSeconds = 60;

export function activeTime(now = Date.now) {
  const clock = {
    seconds: 0,
    last: null,
    act() {
      const time = now();
      const gap = time - clock.last;
      if (clock.last !== null && gap <= idleSeconds * 1000) clock.seconds += gap / 1000;
      clock.last = time;
    },
    // The seconds claimed by one save. The next claim starts from zero.
    take() {
      const seconds = Math.round(clock.seconds);
      clock.seconds = 0;
      return seconds;
    },
  };
  return clock;
}
