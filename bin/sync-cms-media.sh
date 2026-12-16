#! /bin/bash

CMS_MEDIA_ZIP="op://WMA_Developers/4wl6wkerf6kobcuqolptpl6io4/cms-media.tgz"
op read ${CMS_MEDIA_ZIP} | tar -xzv -C server/cms
