# skillberry_store_sdk.CliApi

All URIs are relative to *http://localhost*

Method | HTTP request | Description
------------- | ------------- | -------------
[**download_cli**](CliApi.md#download_cli) | **GET** /cli/download | Download the sbs CLI executable for a platform


# **download_cli**
> download_cli(platform=platform, format=format)

Download the sbs CLI executable for a platform

Returns the native `sbs` executable. The response carries the artifact's sha256 in `X-SBS-SHA256`, so a client can verify what it received — send `HEAD` to read it without transferring the file.

### Example


```python
import skillberry_store_sdk
from skillberry_store_sdk.rest import ApiException
from pprint import pprint

# Defining the host is optional and defaults to http://localhost
# See configuration.py for a list of all supported configuration parameters.
configuration = skillberry_store_sdk.Configuration(
    host = "http://localhost"
)


# Enter a context with an instance of the API client
with skillberry_store_sdk.ApiClient(configuration) as api_client:
    # Create an instance of the API class
    api_instance = skillberry_store_sdk.CliApi(api_client)
    platform = 'platform_example' # str | Artifact platform id (<goos>-<goarch>): linux-amd64, linux-arm64, darwin-amd64, darwin-arm64, windows-amd64. Detected from the request when omitted. (optional)
    format = 'raw' # str | `raw` for the bare executable, `archive` for a tar.gz/zip that preserves the executable bit and carries the licence notice. (optional) (default to 'raw')

    try:
        # Download the sbs CLI executable for a platform
        api_instance.download_cli(platform=platform, format=format)
    except Exception as e:
        print("Exception when calling CliApi->download_cli: %s\n" % e)
```



### Parameters


Name | Type | Description  | Notes
------------- | ------------- | ------------- | -------------
 **platform** | **str**| Artifact platform id (&lt;goos&gt;-&lt;goarch&gt;): linux-amd64, linux-arm64, darwin-amd64, darwin-arm64, windows-amd64. Detected from the request when omitted. | [optional] 
 **format** | **str**| &#x60;raw&#x60; for the bare executable, &#x60;archive&#x60; for a tar.gz/zip that preserves the executable bit and carries the licence notice. | [optional] [default to &#39;raw&#39;]

### Return type

void (empty response body)

### Authorization

No authorization required

### HTTP request headers

 - **Content-Type**: Not defined
 - **Accept**: application/json

### HTTP response details

| Status code | Description | Response headers |
|-------------|-------------|------------------|
**200** | Successful Response |  -  |
**422** | Validation Error |  -  |

[[Back to top]](#) [[Back to API list]](../README.md#documentation-for-api-endpoints) [[Back to Model list]](../README.md#documentation-for-models) [[Back to README]](../README.md)

