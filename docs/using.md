# Using Media Sync

Basic principle is that media-sync daemon COPY or MOVE your pictures from Mergin Maps server to other storage backend. Here is an example of MOVE operation:
![Overview](images/overview.png)

Sync works in two modes, in COPY mode, where media files are only copied to external drive and MOVE mode, where files are
subsequently removed from Mergin Maps project (on cloud).

Also user can choose whether references to media files should be updated.

Only files needed for the sync are downloaded from the Mergin Maps project to the local checkout in
`<system temp dir>/mediasync/<project name>` (see `working_dir`) - media files
with `allowed_extensions` (under `base_path` if set) and geopackages listed in `references` of the project. Other project files (e.g. QGIS project,
basemaps) are not downloaded. If the configuration of synced files changes, the project is downloaded again.

Settings are defined in the `config.yaml` file (see [config.yaml.default](../config.yaml.default) for all of them).

## Configuring projects
Multiple Mergin Maps projects can be synced by a single media-sync instance. Mergin Maps credentials, driver and
driver connection settings are shared, while each project in the `projects` list has its own settings:

```yaml
driver: local
mergin:
  username: john
  password: myStrongPassword

projects:
  - project_name: john/my_project      # full project name (required)
    base_path: photos/                 # optional, sync only files in this directory
    dest: /data/my_project             # local driver: destination directory
    references:                        # optional, see below
      - file: my_survey.gpkg
        table: my_table
        local_path_column: col_with_path
        driver_path_column: col_with_ext_url
  - project_name: john/other_project
    dest: /data/other_project
```

| Driver | Project setting | Description |
|---|---|---|
| `local` | `dest` | Destination directory (required). |
| `s3` | `bucket_subpath` | Optional folder within the bucket, overrides `s3.bucket_subpath`. |
| `google_drive` | `folder` | Name of the folder (required). |

The `projects` list is best defined in a config file. If syncing of one project fails, the other projects are still synced.

**Note:** `mergin.project_name`, `references` and `local.dest` settings from previous releases are no longer supported,
move them to the `projects` list.

## Running with Docker
Prepare `config.yaml` (see [config.yaml.default](../config.yaml.default)) and mount it to the container:
```shell
  docker run -it \
  -v ${PWD}:/settings \
  -v /tmp/mediasync:/data \
  lutraconsulting/mergin-media-sync /settings/config.yaml
```
The sync process will start, regularly checking Mergin Maps service copy/move media files from Mergin Maps projects to an external storage.
Local drive is a default backend, you need to mount volume from host machine for data to persist.

## Update reference table in geopackage
If you want to modify references to media files in some geopackage in your project, please make sure you have two columns there,
one with reference to local file and another for external URL where file can be downloaded from.

To update references to media files (probably useful with MOVE mode), set `operation_mode: move` and add `references` to the project
(see above). Make sure you have correct structure of your .gpkg file. Otherwise leave `references` empty (no references are updated by default).

## Using S3 backend
To upload files to AWS S3 bucket, switch to `s3` driver in `config.yaml`:
```yaml
driver: s3
s3:
  bucket: my-media-bucket
  region: eu-west-1
  access_key: access-key
  secret_key: secret-key
  create_bucket: false
```

| Setting | Description |
|---|---|
| `bucket` | Name of the bucket (required). |
| `region` | AWS region of the bucket, e.g. `eu-west-1`. Required for AWS S3. |
| `access_key`, `secret_key` | Access key of IAM user. If not set, [default AWS credentials chain](https://boto3.amazonaws.com/v1/documentation/api/latest/guide/credentials.html) is used (e.g. `AWS_*` environment variables or IAM role). |
| `endpoint` | Leave empty for AWS S3. For S3-compatible server either `host:port` or full URL, e.g. `https://s3.example.com`. |
| `secure` | Use https for `endpoint` without scheme (default `true`). |
| `bucket_subpath` | Optional folder within the bucket to store files in, files are stored in the root of the bucket by default. Can be overridden by `bucket_subpath` of each project. |
| `public_url` | Optional base URL used in references instead of the bucket URL, e.g. when files are served through CDN or reverse proxy. |
| `addressing_style` | `auto` (default), `path` or `virtual`. Some S3-compatible servers need `path`. |
| `create_bucket` | Create the bucket if it does not exist (default `true`). Set to `false` if the bucket is managed elsewhere and the user has no permission to create buckets. |

### S3-compatible storage
You can connect media-sync to any S3-compatible object storage backend by setting `s3.endpoint`, e.g. for a self-hosted server:
```yaml
driver: s3
s3:
  endpoint: https://s3.example.com
  access_key: access-key
  secret_key: secret-key
  bucket: destination-bucket
  addressing_style: path
```

Currently we test integration with open source solutions like RustFS, Garage, SeaweedFS and Silo (community maintained MinIO fork) - see [S3-compatible storage](s3-compatible.md) for how to run them with media-sync and make uploaded files readable.

### Migration from MinIO driver
In previous releases (0.5.0 and older) we used MinIO as the default storage object backend but we migrated to AWS S3 since. The old setup is still supported but if you want to migrate to the new configuration you need to set `driver: s3` and move the settings from the `minio` section to the `s3` section (e.g. `minio.access_key` to `s3.access_key`). `s3.secure` defaults to `true`, so for a server on plain http use `http://` in `s3.endpoint` (or set `secure: false`).

## Using Google Drive backend
For setup instructions and more details, please refer to our [Google Drive guide](google-drive-setup.md).

## Running without Docker

1. set up configuration in config.yaml  (see [config.yaml.default](../config.yaml.default) for a sample)
2. run media-sync
```shell
  pipenv run python3 media_sync.py
```

or as a daemon syncing periodically:
```shell
  pipenv run python3 media_sync_daemon.py
```

## Environment variables
For compatibility, settings can be also overridden by environment variables. A double underscore `__` separates
the config group and the item, e.g. `MERGIN__PASSWORD`, `S3__BUCKET` or `DRIVER`. Environment variables take precedence over
`config.yaml`. The `projects` list can not be set this way, define it in `config.yaml`. The deprecated
`MINIO__*` variables are used when the matching `s3` setting is empty.

## Useful command line options of the daemon

- `config_file_name.yaml` The file name with path of yaml config can be provided. By default the tool uses `config.yaml` file from the current directory.

- `--log-file` specify file to store log info into. If it is not set the log info will only be printed to the console.

- `--log-verbosity` minimal level of messages stored in the log file - `DEBUG`, `INFO`, `WARNING`, `ERROR` or `CRITICAL`. Default is `INFO`.
