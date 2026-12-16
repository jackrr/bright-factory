import { getContext, setContext } from "svelte";
import type { Api } from "./api.ts";

export interface Ctx {
  api: Api;
  signOut: () => void;
}

const KEY = Symbol("api");

export function setApi(ctx: Ctx): void {
  setContext(KEY, ctx);
}

export function useApi(): Ctx {
  return getContext<Ctx>(KEY);
}
