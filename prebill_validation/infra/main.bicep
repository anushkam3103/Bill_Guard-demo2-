// I aim this deployment at the resource group where the approved test app can live.
targetScope = 'resourceGroup'

@description('Unique prefix for resources in the approved Parkar test resource group.')
param namePrefix string

@description('Full container image reference from the approved registry.')
param containerImage string

@description('Azure region approved for the resource group.')
param location string = resourceGroup().location

@description('Container Apps CPU allocation.')
param cpu string = '0.5'

@description('Container Apps memory allocation.')
param memory string = '1Gi'

@description('Image reference is an input only; configure registry auth using managed identity before deployment.')
// I send app logs to one workspace so Container Apps diagnostics are easy to inspect.
resource logAnalytics 'Microsoft.OperationalInsights/workspaces@2022-10-01' = {
  name: '${namePrefix}-logs'
  location: location
  tags: {
    application: 'billguard'
    environment: 'synthetic-demo'
  }
  properties: {
    sku: {
      name: 'PerGB2018'
    }
    retentionInDays: 30
    workspaceCapping: {
      dailyQuotaGb: 1
    }
  }
}

resource containerEnvironment 'Microsoft.App/managedEnvironments@2024-03-01' = {
  name: '${namePrefix}-env'
  location: location
  tags: {
    application: 'billguard'
    environment: 'synthetic-demo'
  }
  properties: {
    appLogsConfiguration: {
      destination: 'log-analytics'
      logAnalyticsConfiguration: {
        customerId: logAnalytics.properties.customerId
        sharedKey: logAnalytics.listKeys().primarySharedKey
      }
    }
  }
}

resource billguardApp 'Microsoft.App/containerApps@2024-03-01' = {
  name: '${namePrefix}-api'
  location: location
  tags: {
    application: 'billguard'
    environment: 'synthetic-demo'
  }
  identity: {
    type: 'SystemAssigned'
  }
  properties: {
    managedEnvironmentId: containerEnvironment.id
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: {
        external: true
        targetPort: 8000
        transport: 'auto'
        allowInsecure: false
      }
    }
    template: {
      containers: [
        {
          name: 'billguard'
          image: containerImage
          resources: {
            cpu: json(cpu)
            memory: memory
          }
          env: [
            {
              name: 'APP_ENV'
              value: 'azure'
            }
            {
              name: 'AGENT_MODE'
              value: 'adk'
            }
          ]
        }
      ]
      scale: {
        minReplicas: 0
        maxReplicas: 2
        rules: [
          {
            name: 'http'
            http: {
              metadata: {
                concurrentRequests: '20'
              }
            }
          }
        ]
      }
    }
  }
}

output appUrl string = 'https://${billguardApp.properties.configuration.ingress.fqdn}'

