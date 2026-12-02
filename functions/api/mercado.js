import { responderJsonR2 } from "../../lib/edge_r2.js";

export async function onRequestGet({ env }) {
  return responderJsonR2(env, "mercado.json", 120);
}
