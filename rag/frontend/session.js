const store = {
  get(k) { try { return sessionStorage.getItem(k); } catch { return null; } },
  set(k, v) { try { sessionStorage.setItem(k, v); } catch {} },
  del(k) { try { sessionStorage.removeItem(k); } catch {} },
};
const claims = (jwt) => JSON.parse(decodeURIComponent(escape(
  atob(jwt.split(".")[1].replace(/-/g, "+").replace(/_/g, "/")))));
const valid = (jwt) => { try { return claims(jwt).exp * 1000 > Date.now() + 60000; } catch { return false; } };
function isStaff(jwt) {
  if (!valid(jwt)) return false;
  const groups = claims(jwt)["cognito:groups"];
  return Array.isArray(groups) && groups.includes("staff");
}
