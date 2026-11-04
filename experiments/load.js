// k6 load profile used in every run: open-model constant arrival rate, so that the
// offered load does not drop when the system under test slows down.
//   k6 run -e TARGET_URL=https://.../api/items -e RATE=20 -e DURATION=8m \
//          --out json=raw/k6.json experiments/load.js
import http from "k6/http";
import { check } from "k6";

const RATE = parseInt(__ENV.RATE || "20");

export const options = {
  discardResponseBodies: false,
  scenarios: {
    steady: {
      executor: "constant-arrival-rate",
      rate: RATE,
      timeUnit: "1s",
      duration: __ENV.DURATION || "8m",
      preAllocatedVUs: Math.max(10, RATE * 2),
      maxVUs: Math.max(50, RATE * 10),
    },
  },
  summaryTrendStats: ["med", "p(95)", "p(99)", "max"],
};

export default function () {
  const res = http.get(__ENV.TARGET_URL, { timeout: "10s", tags: { name: "items" } });
  check(res, { "status is 2xx": (r) => r.status >= 200 && r.status < 300 });
}
