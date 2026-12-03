# UpdatePolicy

When a detected change to the served skill is applied (§10.3 R2).  ``auto`` applies a change as soon as it is detected. ``notify`` records it as pending and applies it only when someone calls apply-update. There is no ``pinned`` policy: pinning is what a UUID reference means.

## Enum

* `AUTO` (value: `'auto'`)

* `NOTIFY` (value: `'notify'`)

[[Back to Model list]](../README.md#documentation-for-models) [[Back to API list]](../README.md#documentation-for-api-endpoints) [[Back to README]](../README.md)


