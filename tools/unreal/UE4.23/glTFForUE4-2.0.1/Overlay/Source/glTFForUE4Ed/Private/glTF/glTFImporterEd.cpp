// Copyright 2016 - 2020 Code 4 Game, Org. All Rights Reserved.

#include "glTFForUE4EdPrivatePCH.h"
#include "glTF/glTFImporterEd.h"

#include "glTF/glTFImporterEdStaticMesh.h"
#include "glTF/glTFImporterEdSkeletalMesh.h"

#include <EditorFramework/AssetImportData.h>
#include <Animation/SkeletalMeshActor.h>
#include <Camera/CameraActor.h>
#include <Camera/CameraComponent.h>

#define LOCTEXT_NAMESPACE "glTFForUE4EdModule"

TSharedPtr<FglTFImporterEd> FglTFImporterEd::Get(UFactory* InFactory, UObject* InParent, FName InName, EObjectFlags InFlags, class FFeedbackContext* InFeedbackContext)
{
    TSharedPtr<FglTFImporterEd> glTFImporterEd = MakeShareable(new FglTFImporterEd);
    glTFImporterEd->Set(InParent, InName, InFlags, InFeedbackContext);
    glTFImporterEd->InputFactory = InFactory;
    return glTFImporterEd;
}

FglTFImporterEd::FglTFImporterEd()
    : Super()
    , InputFactory(nullptr)
{
    //
}

FglTFImporterEd::~FglTFImporterEd()
{
    //
}

UObject* FglTFImporterEd::Create(const TWeakPtr<FglTFImporterOptions>& InglTFImporterOptions
    , const std::shared_ptr<libgltf::SGlTF>& InGlTF, const FglTFBuffers& InglTFBuffers
    , const glTFForUE4::FFeedbackTaskWrapper& InFeedbackTaskWrapper) const
{
    if (!InGlTF)
    {
        UE_LOG(LogglTFForUE4Ed, Error, TEXT("Invalid InGlTF!"));
        return nullptr;
    }

    if (!InGlTF->asset || InGlTF->asset->version != GLTF_TCHAR_TO_GLTFSTRING(TEXT("2.0")))
    {
        const FString AssetVersion = (InGlTF->asset != nullptr) ? GLTF_GLTFSTRING_TO_TCHAR(InGlTF->asset->version.c_str()) : TEXT("none");
        UE_LOG(LogglTFForUE4Ed, Error, TEXT("Invalid version: %s!"), *AssetVersion);
        return nullptr;
    }

    const TSharedPtr<FglTFImporterOptions> glTFImporterOptions = InglTFImporterOptions.Pin();
    check(glTFImporterOptions->Details);

    FlushRenderingCommands();

    std::vector<std::shared_ptr<libgltf::SScene>> Scenes;
    if (!glTFImporterOptions->Details->bImportAllScene && InGlTF->scene)
    {
        Scenes.push_back(InGlTF->scenes[(int32)(*InGlTF->scene)]);
    }
    else if (InGlTF->scenes.size() > 0)
    {
        Scenes = InGlTF->scenes;
    }

    if (Scenes.empty())
    {
        UE_LOG(LogglTFForUE4Ed, Error, TEXT("No scene!"));
        return nullptr;
    }

    FglTFImporterCollection glTFImporterCollection;
    if (!FglTFImporter::GetNodeInfos(InGlTF, glTFImporterCollection.NodeInfos))
    {
        //TODO: print a message
        return nullptr;
    }

    /// make sure the target world
    if (glTFImporterOptions->Details->bImportLevel)
    {
        if (glTFImporterOptions->Details->ImportLevelTemplate.IsValid())
        {
            /// create a world by a template
            UPackage* NewAssetPackage = LoadPackage(nullptr, *glTFImporterOptions->FilePathInEngine, LOAD_None);
            if (!NewAssetPackage)
            {
                NewAssetPackage = CreatePackage(nullptr, *glTFImporterOptions->FilePathInEngine);
                checkSlow(NewAssetPackage);
                glTFImporterCollection.TargetWorld = Cast<UWorld>(StaticDuplicateObject(glTFImporterOptions->Details->ImportLevelTemplate.TryLoad(), NewAssetPackage, InputName, InputFlags, UWorld::StaticClass()));
            }
            else
            {
                /// don't spawn the actor in the exist level
                glTFImporterOptions->Details->bImportLevel = false;
            }
        }
        else
        {
            glTFImporterCollection.TargetWorld = GEditor ? GEditor->GetEditorWorldContext(false).World() : nullptr;
        }
    }
    else
    {
        glTFImporterCollection.TargetWorld = nullptr;
    }

    // scale the transform
    if (glTFImporterOptions->Details->MeshScaleRatio != 1.0f)
    {
        const FVector ScaleVector(glTFImporterOptions->Details->MeshScaleRatio);
        const FTransform ScaleTransform(FQuat::Identity, FVector::ZeroVector, ScaleVector);
        for (TPair<int32, FglTFImporterNodeInfo>& NodeInfo : glTFImporterCollection.NodeInfos)
        {
            FglTFImporterNodeInfo& NodeInfoValue = NodeInfo.Value;
            NodeInfoValue.AbsoluteTransform.ScaleTranslation(ScaleVector);
        }
    }

    UObject* CreatedObject = nullptr;
    for (const std::shared_ptr<libgltf::SScene>& ScenePtr : Scenes)
    {
        UObject* ObjectNode = CreateNodes(InglTFImporterOptions, InGlTF, ScenePtr->nodes, InglTFBuffers, glTFImporterCollection);
        if (!CreatedObject) CreatedObject = ObjectNode;
    }

    // Camera nodes can precede or follow the skinned mesh in the scene tree.
    // Resolve their parent joints only after every skeletal mesh actor is known.
    ImportPendingCameras(InGlTF, glTFImporterCollection);

    return CreatedObject;
}

UObject* FglTFImporterEd::CreateNodes(const TWeakPtr<FglTFImporterOptions>& InglTFImporterOptions
    , const std::shared_ptr<libgltf::SGlTF>& InGlTF, const std::vector<std::shared_ptr<libgltf::SGlTFId>>& InNodeIdPtrs, const FglTFBuffers& InglTFBuffers
    , FglTFImporterCollection& InOutglTFImporterCollection) const
{
    UObject* CreatedObject = nullptr;
    for (const std::shared_ptr<libgltf::SGlTFId>& NodeIdPtr : InNodeIdPtrs)
    {
        UObject* ObjectNode = CreateNode(InglTFImporterOptions, InGlTF, NodeIdPtr, InglTFBuffers, InOutglTFImporterCollection);
        if (!CreatedObject) CreatedObject = ObjectNode;
    }
    return CreatedObject;
}

UObject* FglTFImporterEd::CreateNode(const TWeakPtr<FglTFImporterOptions>& InglTFImporterOptions
    , const std::shared_ptr<libgltf::SGlTF>& InGlTF, const std::shared_ptr<libgltf::SGlTFId>& InNodeIdPtr, const FglTFBuffers& InglTFBuffers
    , FglTFImporterCollection& InOutglTFImporterCollection) const
{
    if (!InNodeIdPtr) return nullptr;
    const int32 glTFNodeId = *InNodeIdPtr;
    if (glTFNodeId < 0 || glTFNodeId >= static_cast<int32>(InGlTF->nodes.size())) return nullptr;
    const std::shared_ptr<libgltf::SNode>& glTFNodePtr = InGlTF->nodes[glTFNodeId];
    if (!glTFNodePtr) return nullptr;

    const TSharedPtr<FglTFImporterOptions> glTFImporterOptions = InglTFImporterOptions.Pin();
    check(glTFImporterOptions->Details);

    const FglTFImporterNodeInfo& NodeInfo = InOutglTFImporterCollection.FindNodeInfo(glTFNodeId);
    const FTransform TransformScale(FQuat::Identity, FVector::ZeroVector, FVector(glTFImporterOptions->Details->MeshScaleRatio));
    const FTransform TransformMesh = glTFImporterOptions->Details->bApplyAbsoluteTransform
        ? (NodeInfo.AbsoluteTransform * TransformScale)
        : TransformScale;
    const FTransform TransformActor = glTFImporterOptions->Details->bApplyAbsoluteTransform
        ? FTransform::Identity
        : NodeInfo.AbsoluteTransform;

    TArray<UObject*> CreatedObjects;
    if (!!(glTFNodePtr->mesh))
    {
        if (!glTFImporterOptions->Details->bImportSkeletalMesh || !glTFNodePtr->skin)
        {
            UStaticMesh* NewStaticMesh = FglTFImporterEdStaticMesh::Get(InputFactory, InputParent, InputName, InputFlags, FeedbackContext)
                ->CreateStaticMesh(InglTFImporterOptions, InGlTF, glTFNodePtr->mesh, InglTFBuffers, TransformMesh, InOutglTFImporterCollection);
            FglTFImporterEd::UpdateAssetImportData(NewStaticMesh, InglTFImporterOptions);
            CreatedObjects.Emplace(NewStaticMesh);
            if (glTFImporterOptions->Details->bImportLevel)
            {
                SpawnStaticMeshActor(InOutglTFImporterCollection.TargetWorld, TransformActor, NewStaticMesh);
            }
        }
        else
        {
            USkeletalMesh* NewSkeletalMesh = FglTFImporterEdSkeletalMesh::Get(InputFactory, InputParent, InputName, InputFlags, FeedbackContext)
                ->CreateSkeletalMesh(InglTFImporterOptions, InGlTF, glTFNodePtr->mesh, glTFNodePtr->skin, InglTFBuffers, TransformMesh, InOutglTFImporterCollection);
            FglTFImporterEd::UpdateAssetImportData(NewSkeletalMesh, InglTFImporterOptions);
            CreatedObjects.Emplace(NewSkeletalMesh);
            if (glTFImporterOptions->Details->bImportLevel)
            {
                UWorld* TargetWorld = InOutglTFImporterCollection.TargetWorld;
                ASkeletalMeshActor* SkeletalMeshActor = TargetWorld
                    ? TargetWorld->SpawnActor<ASkeletalMeshActor>(ASkeletalMeshActor::StaticClass(), TransformActor)
                    : nullptr;
                USkeletalMeshComponent* SkeletalMeshComponent = SkeletalMeshActor
                    ? SkeletalMeshActor->GetSkeletalMeshComponent()
                    : nullptr;

                if (SkeletalMeshComponent)
                {
                    SkeletalMeshComponent->SetSkeletalMesh(NewSkeletalMesh);

                    const int32 SkinId = *glTFNodePtr->skin;
                    if (SkinId >= 0 && SkinId < static_cast<int32>(InGlTF->skins.size()))
                    {
                        const std::shared_ptr<libgltf::SSkin>& Skin = InGlTF->skins[SkinId];
                        const FString SkinName = Skin
                            ? GLTF_GLTFSTRING_TO_TCHAR(Skin->name.c_str())
                            : FString();

                        if (Skin)
                        {
                            for (int32 JointIndex = 0; JointIndex < static_cast<int32>(Skin->joints.size()); ++JointIndex)
                            {
                                const std::shared_ptr<libgltf::SGlTFId>& JointIdPtr = Skin->joints[JointIndex];
                                if (!JointIdPtr) continue;

                                const int32 JointNodeIndex = *JointIdPtr;
                                if (JointNodeIndex < 0 || JointNodeIndex >= static_cast<int32>(InGlTF->nodes.size())) continue;

                                const std::shared_ptr<libgltf::SNode>& JointNode = InGlTF->nodes[JointNodeIndex];
                                FString BoneNameString;
                                if (!JointNode || JointNode->name.empty())
                                {
                                    BoneNameString = FString::Printf(TEXT("Bone_%s_%d"), *SkinName, JointNodeIndex);
                                }
                                else
                                {
                                    FString JointNodeName = GLTF_GLTFSTRING_TO_TCHAR(JointNode->name.c_str());
                                    JointNodeName.TrimStartAndEndInline();
                                    JointNodeName.ReplaceInline(TEXT(" "), TEXT("-"));
                                    BoneNameString = FString::Printf(TEXT("Bone_%s_%d_%s"), *SkinName, JointNodeIndex, *JointNodeName);
                                }

                                const FName BoneName(*BoneNameString);
                                if (NewSkeletalMesh->RefSkeleton.FindBoneIndex(BoneName) != INDEX_NONE)
                                {
                                    InOutglTFImporterCollection.NodeIndexToSkeletalMeshComponents.Add(JointNodeIndex, SkeletalMeshComponent);
                                    InOutglTFImporterCollection.NodeIndexToBoneNames.Add(JointNodeIndex, BoneName);
                                }
                                else
                                {
                                    UE_LOG(LogglTFForUE4Ed, Warning,
                                        TEXT("The imported skeleton has no bone for glTF joint node %d (%s). Camera attachment will be skipped."),
                                        JointNodeIndex, *BoneNameString);
                                }
                            }
                        }
                    }
                }
            }
        }
    }
    if (!!(glTFNodePtr->camera))
    {
        if (glTFImporterOptions->Details->bImportLevel)
        {
            InOutglTFImporterCollection.PendingCameraNodeIndices.AddUnique(glTFNodeId);
        }
        else
        {
            UE_LOG(LogglTFForUE4Ed, Warning,
                TEXT("Camera node %d is present, but camera actors are created only when Import Level is enabled."),
                glTFNodeId);
        }
    }

    if (!glTFNodePtr->children.empty())
    {
        UObject* ObjectChlid = CreateNodes(InglTFImporterOptions, InGlTF, glTFNodePtr->children, InglTFBuffers, InOutglTFImporterCollection);
        CreatedObjects.Emplace(ObjectChlid);
    }
    return ((CreatedObjects.Num() > 0) ? CreatedObjects[0] : nullptr);
}

void FglTFImporterEd::ImportPendingCameras(
    const std::shared_ptr<libgltf::SGlTF>& InGlTF,
    FglTFImporterCollection& InOutCollection) const
{
    if (!InGlTF || !InOutCollection.TargetWorld) return;

    for (int32 CameraNodeIndex : InOutCollection.PendingCameraNodeIndices)
    {
        if (CameraNodeIndex < 0 || CameraNodeIndex >= static_cast<int32>(InGlTF->nodes.size())) continue;

        const std::shared_ptr<libgltf::SNode>& CameraNode = InGlTF->nodes[CameraNodeIndex];
        if (!CameraNode || !CameraNode->camera) continue;

        const int32 CameraIndex = *CameraNode->camera;
        if (CameraIndex < 0 || CameraIndex >= static_cast<int32>(InGlTF->cameras.size())) continue;

        const std::shared_ptr<libgltf::SCamera>& CameraData = InGlTF->cameras[CameraIndex];
        if (!CameraData) continue;

        const FglTFImporterNodeInfo& CameraNodeInfo = InOutCollection.FindNodeInfo(CameraNodeIndex);

        // Find the nearest ancestor that belongs to an imported skin. Accumulate
        // intermediate node transforms so the camera keeps its local pose to bone.
        int32 AncestorNodeIndex = CameraNodeInfo.ParentIndex;
        int32 BoneAncestorNodeIndex = INDEX_NONE;
        FTransform CameraRelativeToBone = CameraNodeInfo.RelativeTransform;

        while (AncestorNodeIndex != INDEX_NONE)
        {
            if (InOutCollection.NodeIndexToSkeletalMeshComponents.Contains(AncestorNodeIndex))
            {
                BoneAncestorNodeIndex = AncestorNodeIndex;
                break;
            }

            const FglTFImporterNodeInfo& AncestorInfo = InOutCollection.FindNodeInfo(AncestorNodeIndex);
            if (AncestorInfo.ParentIndex == INDEX_NONE) break;

            CameraRelativeToBone = CameraRelativeToBone * AncestorInfo.RelativeTransform;
            AncestorNodeIndex = AncestorInfo.ParentIndex;
        }

        ACameraActor* CameraActor = InOutCollection.TargetWorld->SpawnActor<ACameraActor>(
            ACameraActor::StaticClass(), CameraNodeInfo.AbsoluteTransform);
        if (!CameraActor) continue;

        CameraActor->SetActorLabel(
            CameraNode->name.empty()
                ? FString::Printf(TEXT("glTF_Camera_%d"), CameraNodeIndex)
                : GLTF_GLTFSTRING_TO_TCHAR(CameraNode->name.c_str()));

        if (BoneAncestorNodeIndex != INDEX_NONE)
        {
            USkeletalMeshComponent* ParentSkeletalMesh =
                InOutCollection.NodeIndexToSkeletalMeshComponents[BoneAncestorNodeIndex];
            const FName BoneName = InOutCollection.NodeIndexToBoneNames[BoneAncestorNodeIndex];

            if (ParentSkeletalMesh && BoneName != NAME_None)
            {
                CameraActor->AttachToComponent(
                    ParentSkeletalMesh,
                    FAttachmentTransformRules::SnapToTargetNotIncludingScale,
                    BoneName);
                CameraActor->SetActorRelativeTransform(CameraRelativeToBone);
            }
        }

        UCameraComponent* CameraComponent = CameraActor->GetCameraComponent();
        if (!CameraComponent) continue;

        if (CameraData->type == GLTF_TCHAR_TO_GLTFSTRING(TEXT("perspective")) && CameraData->perspective)
        {
            const float AspectRatio = CameraData->perspective->aspectRatio > KINDA_SMALL_NUMBER
                ? CameraData->perspective->aspectRatio
                : (16.0f / 9.0f);

            if (CameraData->perspective->yfov > 0.0f)
            {
                // glTF stores vertical FOV; UCameraComponent expects horizontal FOV.
                const float HorizontalFovRadians = 2.0f * FMath::Atan(
                    FMath::Tan(CameraData->perspective->yfov * 0.5f) * AspectRatio);
                CameraComponent->SetFieldOfView(FMath::RadiansToDegrees(HorizontalFovRadians));
            }

            CameraComponent->AspectRatio = AspectRatio;
            CameraComponent->bConstrainAspectRatio = CameraData->perspective->aspectRatio > KINDA_SMALL_NUMBER;
            CameraComponent->SetProjectionMode(ECameraProjectionMode::Perspective);
        }
        else if (CameraData->type == GLTF_TCHAR_TO_GLTFSTRING(TEXT("orthographic")) && CameraData->orthographic)
        {
            const float XMag = CameraData->orthographic->xmag;
            const float YMag = CameraData->orthographic->ymag;
            CameraComponent->SetProjectionMode(ECameraProjectionMode::Orthographic);
            CameraComponent->OrthoWidth = XMag * 2.0f;
            if (YMag > KINDA_SMALL_NUMBER)
            {
                CameraComponent->AspectRatio = XMag / YMag;
                CameraComponent->bConstrainAspectRatio = true;
            }
        }
        else
        {
            UE_LOG(LogglTFForUE4Ed, Warning,
                TEXT("glTF camera %d has no supported perspective or orthographic projection."),
                CameraIndex);
        }
    }

    InOutCollection.PendingCameraNodeIndices.Empty();
}

bool FglTFImporterEd::SetAssetImportData(UObject* InObject, const FglTFImporterOptions& InglTFImporterOptions)
{
    if (!InObject) return false;
    // just supports `UStaticMesh` and `USkeletalMesh`
    if (!InObject->IsA<UStaticMesh>() && !InObject->IsA<USkeletalMesh>())
    {
        return false;
    }

    UglTFImporterEdData* glTFImporterEdData = Cast<UglTFImporterEdData>(GetAssetImportData(InObject));
    if (!glTFImporterEdData)
    {
        glTFImporterEdData = NewObject<UglTFImporterEdData>(InObject);
    }
    glTFImporterEdData->glTFImporterOptions = InglTFImporterOptions;
    glTFImporterEdData->glTFImporterOptions.FilePathInEngine = InObject->GetPathName();
    glTFImporterEdData->Update(InglTFImporterOptions.FilePathInOS);

    if (UStaticMesh* StaticMesh = Cast<UStaticMesh>(InObject))
    {
        StaticMesh->AssetImportData = glTFImporterEdData;
    }
    else if (USkeletalMesh* SkeletalMesh = Cast<USkeletalMesh>(InObject))
    {
        SkeletalMesh->AssetImportData = glTFImporterEdData;
    }
    if (glTFImporterEdData)
    {
        glTFImporterEdData->MarkPackageDirty();
    }
    return true;
}

UAssetImportData* FglTFImporterEd::GetAssetImportData(UObject* InObject)
{
    UAssetImportData* AssetImportData = nullptr;
    if (UStaticMesh* StaticMesh = Cast<UStaticMesh>(InObject))
    {
        AssetImportData = StaticMesh->AssetImportData;
    }
    else if (USkeletalMesh* SkeletalMesh = Cast<USkeletalMesh>(InObject))
    {
        AssetImportData = SkeletalMesh->AssetImportData;
    }
    else if (UTexture* Texture = Cast<UTexture>(InObject))
    {
        AssetImportData = Texture->AssetImportData;
    }
    return AssetImportData;
}

void FglTFImporterEd::UpdateAssetImportData(UObject* InObject, const FString& InFilePathInOS)
{
    if (!InFilePathInOS.IsEmpty())
    {
        if (UAssetImportData* AssetImportData = GetAssetImportData(InObject))
        {
            AssetImportData->Update(InFilePathInOS);
        }
    }

    if (InObject)
    {
        InObject->PostEditChange();
        InObject->MarkPackageDirty();
    }
}

void FglTFImporterEd::UpdateAssetImportData(UObject* InObject, const TWeakPtr<FglTFImporterOptions>& InglTFImporterOptions)
{
    if (!InglTFImporterOptions.IsValid())
    {
        return;
    }

    const TSharedPtr<FglTFImporterOptions> glTFImporterOptions = InglTFImporterOptions.Pin();

    if (!glTFImporterOptions->FilePathInOS.IsEmpty())
    {
        SetAssetImportData(InObject, *glTFImporterOptions);
    }

    if (InObject)
    {
        InObject->PostEditChange();
        InObject->MarkPackageDirty();
    }
}

UglTFImporterEdData::UglTFImporterEdData(const FObjectInitializer& InObjectInitializer)
    : Super(InObjectInitializer)
{
    //
}

#undef LOCTEXT_NAMESPACE
