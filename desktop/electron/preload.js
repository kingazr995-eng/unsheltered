'use strict';
const { contextBridge } = require('electron');
contextBridge.exposeInMainWorld('unsheltered', { platform: 'desktop-d0', version: '0.1.0-d0' });
