const REFRESH_EVENT = "tenderiq:refresh-notifications";

export function requestNotificationRefresh() {
  window.dispatchEvent(new Event(REFRESH_EVENT));
}

export function subscribeToNotificationRefresh(callback) {
  window.addEventListener(REFRESH_EVENT, callback);
  return () => window.removeEventListener(REFRESH_EVENT, callback);
}
