# UpdateToolModuleRequest

Body for ``PUT /tools/{uuid_or_name}/module`` — replacement module source.

## Properties

Name | Type | Description | Notes
------------ | ------------- | ------------- | -------------
**content** | **str** |  | 

## Example

```python
from skillberry_store_sdk.models.update_tool_module_request import UpdateToolModuleRequest

# TODO update the JSON string below
json = "{}"
# create an instance of UpdateToolModuleRequest from a JSON string
update_tool_module_request_instance = UpdateToolModuleRequest.from_json(json)
# print the JSON string representation of the object
print(UpdateToolModuleRequest.to_json())

# convert the object into a dict
update_tool_module_request_dict = update_tool_module_request_instance.to_dict()
# create an instance of UpdateToolModuleRequest from a dict
update_tool_module_request_from_dict = UpdateToolModuleRequest.from_dict(update_tool_module_request_dict)
```
[[Back to Model list]](../README.md#documentation-for-models) [[Back to API list]](../README.md#documentation-for-api-endpoints) [[Back to README]](../README.md)


