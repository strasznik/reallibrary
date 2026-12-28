# Accounts and reading clients

In Admin → Users choose Libraries beside a reader. All current and future libraries is the default.
Clear it and tick the libraries to share. Leaving the list empty hides the entire catalog. Administrators
always see all libraries. Restricted users see enabled grants only, without the Dump or shared reading plans.
A reading order by first publication is worked out for them from the comics they may open.
Check open registration when setting up a private household, as new accounts start with all libraries.

Saving grants ends browser sessions. A device key or signed media link must resolve the account's current
access on each new request. Files already downloaded and requests already in progress remain on the device.
The server retains progress so it can reappear when access returns.

For changes to OPDS, KoSync, CrossPoint, signed streams, MCP and [Now Reading](NOW_READING.md), check both
a filtered list and a direct item URL. Use separate sessions for two users. Warm the unrestricted cache
first, then remove a grant and confirm the restricted client cannot open the item. See the [request scope](architecture.md).
