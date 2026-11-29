export function isSharedListingPath(pathname: string): boolean {
  return pathname === "/s" || pathname.startsWith("/s/");
}

export function shouldSendRumEvent(event: unknown, pathname: string): boolean {
  return !isSharedListingPath(pathname) && !/(?:\/s\/|\/public\/listings\/|%2fs%2f|%2fpublic%2flistings%2f)/i.test(JSON.stringify(event));
}
